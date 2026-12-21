import re
from http.client import HTTPConnection, HTTPException
from socket import SHUT_RDWR
from threading import Timer
from uuid import uuid4

LOCAL_URL = re.compile(r"http://(127\.0\.0\.1|\[::1\]):([0-9]{1,5})/ocr")
TIMEOUT = 4
MAX_PNG = 8 * 1024 * 1024
MAX_RESPONSE = 128 * 1024
HEADING = re.compile(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+")
EMPHASIS = re.compile(r"(\*\*|__)([^\r\n]+?)\1")


def local_address(url):
    match = LOCAL_URL.fullmatch(url)
    if match and 1 <= int(match[2]) <= 65535:
        return match[1].strip("[]"), int(match[2])
    return None


class OCRSession:
    def __init__(self, address):
        self.address = address
        self.unavailable = False

    def recognize(self, image):
        if self.unavailable or len(image) > MAX_PNG:
            return ""
        boundary = uuid4().hex
        body = (
            (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="file"; filename="page.png"\r\n'
                "Content-Type: image/png\r\n\r\n"
            ).encode("ascii")
            + image
            + f"\r\n--{boundary}--\r\n".encode("ascii")
        )
        connection = HTTPConnection(*self.address, timeout=TIMEOUT)
        timer = None
        try:
            connection.connect()
            peer = connection.sock

            def stop_io():
                try:
                    peer.shutdown(SHUT_RDWR)
                except OSError:
                    pass

            timer = Timer(TIMEOUT, stop_io)
            timer.daemon = True
            timer.start()
            connection.request(
                "POST",
                "/ocr",
                body,
                {"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            response = connection.getresponse()
            media_type = response.headers.get("Content-Type", "").partition(";")[0]
            if response.status != 200 or media_type.strip().lower() != "text/markdown":
                raise ValueError("Неподдерживаемый ответ OCR")
            length = response.length
            data = response.read(MAX_RESPONSE + 1)
            if len(data) > MAX_RESPONSE or (length is not None and len(data) != length):
                raise ValueError("Некорректный текст OCR")
            text = data.decode("utf-8")
            if "\x00" in text:
                raise ValueError("Некорректный текст OCR")
            return EMPHASIS.sub(r"\2", HEADING.sub("", text))
        except (OSError, HTTPException, ValueError):
            self.unavailable = True
            return ""
        finally:
            if timer is not None:
                timer.cancel()
            connection.close()
