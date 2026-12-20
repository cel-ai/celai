from loguru import logger as log
import aiohttp
import os
import mimetypes
from typing import Union, Dict, Any, Optional
from cel.connectors.whatsapp.constants import BASE_URL
from cel.connectors.whatsapp.utils import build_headers
from cel.connectors.whatsapp.errors import WhatsAppMediaError


DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=30, connect=10)


def _graph_url(base_url: str | None) -> str:
    return (base_url or BASE_URL).rstrip("/")


async def upload_media(media: str,
                       token: str,
                       phone_number_id: str,
                       base_url: str | None = None,
                       session: Optional[aiohttp.ClientSession] = None,
                       timeout: Optional[aiohttp.ClientTimeout] = None) -> Union[Dict[Any, Any], None]:
    """
    Uploads a media to the cloud api and returns the id of the media

    Args:
        media[str]: Path of the media to be uploaded
        token[str]: The Meta Access Token
        phone_number_id[str]: The Meta Phone Number Id
        base_url[str]: Graph API base URL, defaults to Meta's
        session[aiohttp.ClientSession]: Optional session for connection pooling
        timeout[aiohttp.ClientTimeout]: Optional timeout, defaults to 30s total / 10s connect

    ref: https://developers.facebook.com/docs/whatsapp/cloud-api/reference/media#
    """
    assert token is not None, "Token not provided"
    assert phone_number_id is not None, "Phone number id not provided"
    assert media is not None, "Media not provided"

    url = f"{_graph_url(base_url)}/{phone_number_id}/media"
    effective_timeout = timeout or DEFAULT_TIMEOUT

    mime_type = mimetypes.guess_type(media)[0] or "application/octet-stream"
    file_path = os.path.realpath(media)
    filename = os.path.basename(file_path)

    with open(file_path, "rb") as f:
        file_content = f.read()

    async def do_upload(sess: aiohttp.ClientSession) -> Union[Dict[Any, Any], None]:
        form_data = aiohttp.FormData()
        form_data.add_field(
            "file",
            file_content,
            filename=filename,
            content_type=mime_type
        )
        form_data.add_field("messaging_product", "whatsapp")
        form_data.add_field("type", mime_type)

        auth_headers = {"Authorization": f"Bearer {token}"}
        log.info(f"Uploading media {media}")
        async with sess.post(url, headers=auth_headers, data=form_data, timeout=effective_timeout) as r:
            if r.status == 200:
                log.info(f"Media {media} uploaded")
                return await r.json()
            log.info(f"Error uploading media {media}")
            log.info(f"Status code: {r.status}")
            log.info(f"Response: {await r.json()}")
            return None

    if session is not None:
        return await do_upload(session)
    async with aiohttp.ClientSession() as temp_session:
        return await do_upload(temp_session)


async def delete_media(media_id: str,
                       token: str,
                       base_url: str | None = None,
                       session: Optional[aiohttp.ClientSession] = None,
                       timeout: Optional[aiohttp.ClientTimeout] = None) -> Union[Dict[Any, Any], None]:
    """
    Deletes a media from the cloud api

    Args:
        media_id[str]: Id of the media to be deleted
        token[str]: The Meta Access Token
        base_url[str]: Graph API base URL, defaults to Meta's
        session[aiohttp.ClientSession]: Optional session for connection pooling
        timeout[aiohttp.ClientTimeout]: Optional timeout, defaults to 30s total / 10s connect
    """
    assert token is not None, "Token not provided"
    assert media_id is not None, "Media id not provided"

    headers = build_headers(token)
    url = f"{_graph_url(base_url)}/{media_id}"
    effective_timeout = timeout or DEFAULT_TIMEOUT

    async def do_delete(sess: aiohttp.ClientSession) -> Union[Dict[Any, Any], None]:
        log.info(f"Deleting media {media_id}")
        async with sess.delete(url, headers=headers, timeout=effective_timeout) as r:
            if r.status == 200:
                log.info(f"Media {media_id} deleted")
                return await r.json()
            log.info(f"Error deleting media {media_id}")
            log.info(f"Status code: {r.status}")
            log.info(f"Response: {await r.json()}")
            return None

    if session is not None:
        return await do_delete(session)
    async with aiohttp.ClientSession() as temp_session:
        return await do_delete(temp_session)


async def query_media_url(media_id: str,
                          token: str,
                          base_url: str | None = None,
                          session: Optional[aiohttp.ClientSession] = None,
                          timeout: Optional[aiohttp.ClientTimeout] = None) -> str:
    """
    Query media url from media id obtained either by manually uploading media or received media

    Args:
        media_id[str]: Media id of the media
        token[str]: The Meta Access Token
        base_url[str]: Graph API base URL, defaults to Meta's
        session[aiohttp.ClientSession]: Optional session for connection pooling
        timeout[aiohttp.ClientTimeout]: Optional timeout, defaults to 30s total / 10s connect

    Returns:
        str: Media url

    Raises:
        WhatsAppMediaError: When the lookup fails (HTTP error, timeout, missing url, invalid JSON)
    """
    if media_id is None:
        raise WhatsAppMediaError("Media id not provided", media_id=media_id)
    if token is None:
        raise WhatsAppMediaError("Token not provided", media_id=media_id)

    headers = build_headers(token)
    url = f"{_graph_url(base_url)}/{media_id}"
    effective_timeout = timeout or DEFAULT_TIMEOUT

    async def do_query(sess: aiohttp.ClientSession) -> str:
        log.info(f"Querying media url for {media_id}")
        try:
            async with sess.get(url, headers=headers, timeout=effective_timeout) as r:
                raw_body: bytes | None = None
                try:
                    raw_body = await r.read()
                except Exception:
                    pass

                if r.status != 200:
                    reason = f"HTTP {r.status}"
                    try:
                        if raw_body:
                            import json
                            error_json = json.loads(raw_body.decode("utf-8", errors="replace"))
                            if "error" in error_json:
                                reason = error_json["error"].get("message", reason)
                    except Exception:
                        pass
                    log.warning(f"Media url not queried for {media_id}: {reason}")
                    raise WhatsAppMediaError(
                        f"Media lookup failed: {reason}",
                        media_id=media_id,
                        status_code=r.status,
                        reason=reason,
                        raw_response=raw_body,
                    )

                try:
                    if raw_body:
                        import json
                        data = json.loads(raw_body.decode("utf-8", errors="replace"))
                    else:
                        data = await r.json()
                except Exception as e:
                    raise WhatsAppMediaError(
                        f"Invalid JSON in media response: {e}",
                        media_id=media_id,
                        status_code=r.status,
                        reason="invalid_json",
                        raw_response=raw_body,
                    ) from e

                media_url = data.get("url")
                if not media_url:
                    raise WhatsAppMediaError(
                        "Media response missing 'url' field",
                        media_id=media_id,
                        status_code=r.status,
                        reason="missing_url",
                        raw_response=data,
                    )

                log.info(f"Media url queried for {media_id}")
                return media_url

        except aiohttp.ClientError as e:
            raise WhatsAppMediaError(
                f"Network error querying media: {e}",
                media_id=media_id,
                reason="network_error",
            ) from e
        except TimeoutError as e:
            raise WhatsAppMediaError(
                f"Timeout querying media url for {media_id}",
                media_id=media_id,
                reason="timeout",
            ) from e

    if session is not None:
        return await do_query(session)
    async with aiohttp.ClientSession() as temp_session:
        return await do_query(temp_session)


async def download_media(media_url: str,
                         mime_type: str,
                         token: str,
                         file_path: str = "temp",
                         session: Optional[aiohttp.ClientSession] = None,
                         timeout: Optional[aiohttp.ClientTimeout] = None) -> str:
    """
    Download media from media url obtained either by manually uploading media or received media

    Args:
        media_url[str]: Media url of the media
        mime_type[str]: Mime type of the media
        file_path[str]: Path of the file to be downloaded to. Default is "temp"
                        Do not include the file extension. It will be added automatically.
        token[str]: The Meta Access Token
        session[aiohttp.ClientSession]: Optional session for connection pooling
        timeout[aiohttp.ClientTimeout]: Optional timeout, defaults to 30s total / 10s connect

    Returns:
        str: Downloaded file path

    Raises:
        WhatsAppMediaError: When the download fails (HTTP error, timeout, write error)
    """
    if media_url is None:
        raise WhatsAppMediaError("Media url not provided", reason="missing_url")
    if mime_type is None:
        raise WhatsAppMediaError("Mime type not provided", reason="missing_mime_type")
    if token is None:
        raise WhatsAppMediaError("Token not provided", reason="missing_token")

    headers = build_headers(token)
    effective_timeout = timeout or DEFAULT_TIMEOUT

    async def do_download(sess: aiohttp.ClientSession) -> str:
        try:
            async with sess.get(media_url, headers=headers, timeout=effective_timeout) as r:
                if r.status != 200:
                    raise WhatsAppMediaError(
                        f"Media download failed: HTTP {r.status}",
                        status_code=r.status,
                        reason=f"http_{r.status}",
                    )
                content = await r.read()
                extension = mime_type.split("/")[1] if "/" in mime_type else "bin"
                save_file_here = (
                    f"{file_path}.{extension}" if file_path else f"temp.{extension}"
                )
                try:
                    with open(save_file_here, "wb") as f:
                        f.write(content)
                    log.info(f"Media downloaded to {save_file_here}")
                    return save_file_here
                except Exception as e:
                    log.error(f"Error downloading media to {save_file_here}: {e}")
                    raise WhatsAppMediaError(
                        f"Failed to write media file: {e}",
                        reason="write_error",
                    ) from e

        except aiohttp.ClientError as e:
            raise WhatsAppMediaError(
                f"Network error downloading media: {e}",
                reason="network_error",
            ) from e
        except TimeoutError as e:
            raise WhatsAppMediaError(
                "Timeout downloading media",
                reason="timeout",
            ) from e

    if session is not None:
        return await do_download(session)
    async with aiohttp.ClientSession() as temp_session:
        return await do_download(temp_session)
