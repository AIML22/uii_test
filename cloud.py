"""Потоковая загрузка одного публичного файла без учётных данных."""
import ipaddress
import json
import re
import socket
import time
from contextlib import contextmanager
from email.message import Message
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, unquote

import requests
import urllib3

from analysis_pipeline import Problem

LINK = "Укажите общедоступную HTTPS-ссылку на один файл MP4 или WebM."
ACCESS = "Файл недоступен. Проверьте разрешение на скачивание без входа и срок действия ссылки."
NETWORK = "Не удалось скачать запись. Проверьте ссылку и подключение к интернету."
LIMIT = 1024**3
SIZE = "Файл больше 1 ГиБ. Выберите меньшую запись."


def checked(url):
    if not isinstance(url, str) or len(url) > 16384 or re.search(r'[\x00-\x20\\]', url):
        raise Problem(LINK)
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.port not in (None, 443) or "%" in parts.netloc):
        raise Problem(LINK)
    return parts


@contextmanager
def fetch(url):
    for _ in range(7):
        parts = checked(url)
        host = parts.hostname.encode("idna").decode()
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        for record in addresses:
            ip = ipaddress.ip_address(record[4][0])
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise Problem(LINK)
        # Pin the validated address while checking the certificate against the hostname.
        with urllib3.HTTPSConnectionPool(
            addresses[0][4][0], port=443, server_hostname=host, assert_hostname=host,
            cert_reqs="CERT_REQUIRED", timeout=urllib3.Timeout(connect=10, read=30)
        ) as pool:
            target = requests.utils.requote_uri(parts.path or "/")
            if parts.query:
                target += "?" + requests.utils.requote_uri(parts.query)
            with pool.urlopen("GET", target, headers={"Host": host, "Accept-Encoding": "identity"},
                              redirect=False, retries=False, preload_content=False,
                              decode_content=False) as response:
                if response.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, response.headers.get("Location", ""))
                    continue
                if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                    raise Problem(ACCESS)
                yield response, parts
                return
    raise Problem(ACCESS)


def resolve(url):
    parts = checked(url)
    if parts.hostname in {"drive.google.com", "docs.google.com"}:
        query = parse_qs(parts.query)
        match = re.search(r"/file/(?:u/\d+/)?d/([\w-]+)", parts.path)
        file_id = match[1] if match else query.get("id", [""])[0]
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", file_id):
            raise Problem(LINK)
        params = dict(id=file_id, export="download", confirm="t")
        if "resourcekey" in query:
            params["resourcekey"] = query["resourcekey"][0]
        return "https://drive.usercontent.google.com/download?" + urlencode(params)
    if parts.hostname in {"disk.yandex.ru", "disk.yandex.com", "yadi.sk", "disk.360.yandex.ru"}:
        api = "https://cloud-api.yandex.net/v1/disk/public/resources/download?"
        with fetch(api + urlencode({"public_key": url})) as (response, _):
            result = json.loads(response.read(65536))
            if not isinstance(result, dict) or not result.get("href"):
                raise Problem(ACCESS)
            return result["href"]
    return url


def download(url, directory):
    try:
        deadline = time.monotonic() + 1800
        with fetch(resolve(url)) as (response, parts):
            headers = response.headers
            if "html" in headers.get("Content-Type", "").lower():
                raise Problem(ACCESS)
            length = int(headers.get("Content-Length", "0"))
            if length > LIMIT:
                raise Problem(SIZE)
            disposition = Message()
            disposition["Content-Disposition"] = headers.get("Content-Disposition", "")
            name = disposition.get_filename() or unquote(parts.path.split("/")[-1])
            name = re.sub(r'[\x00-\x1f]', '', name.replace("\\", "/").split("/")[-1])
            video = directory / "input"
            with video.open("wb") as dest:
                for block in response.stream(128 * 1024):
                    if time.monotonic() > deadline:
                        raise Problem(NETWORK)
                    if dest.tell() + len(block) > LIMIT:
                        raise Problem(SIZE)
                    dest.write(block)
                if length and dest.tell() != length:
                    raise Problem(NETWORK)
            with video.open("rb") as src:
                header = src.read(12)
            if header[4:8] == b"ftyp":
                ext = ".mp4"
            elif header.startswith(bytes.fromhex("1a45dfa3")):
                ext = ".webm"
            else:
                raise Problem(LINK)
            if Path(name).suffix.lower() != ext:
                name = "Запись из облака" + ext
            return video.rename(video.with_suffix(ext)), name[-240:]
    except (urllib3.exceptions.HTTPError, socket.gaierror, ValueError, requests.RequestException):
        raise Problem(NETWORK) from None
