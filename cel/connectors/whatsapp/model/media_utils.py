import asyncio
from loguru import logger as log
import aiohttp
import os
import mimetypes
from typing import Union, Dict, Any, Optional
from cel.connectors.whatsapp.constants import BASE_URL
from cel.connectors.whatsapp.utils import build_headers
from cel.connectors.whatsapp.exceptions import WhatsAppMediaError


DEFAULT_TIMEOUT_SECONDS = float(os.environ.get("CEL_WHATSAPP_MEDIA_TIMEOUT", "10"))
DEFAULT_TIMEOUT = aiohttp.ClientTimeout(total=DEFAULT_TIMEOUT_SECONDS, connect=5)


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
        timeout[aiohttp.ClientTimeout]: Optional timeout, defaults to 10s total / 5s connect

    ref: https://developers.facebook.com/docs/whatsapp/cloud-api/reference/media#
    """
    if token is None:
        raise ValueError("Token not provided")
    if phone_number_id is None:
        raise ValueError("Phone number id not provided")
    if media is None:
        raise ValueError("Media not provided")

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
        try:
            async with sess.post(url, headers=auth_headers, data=form_data, timeout=effective_timeout) as r:
                if r.status == 200:
                    log.info(f"Media {media} uploaded")
                    return await r.json()
                log.info(f"Error uploading media {media}")
                log.info(f"Status code: {r.status}")
                try:
                    response_body = await r.json()
                    log.info(f"Response: {response_body}")
                except Exception:
                    response_body = await r.text()
                    log.info(f"Response (text): {response_body}")
                return None
        except aiohttp.ClientError as e:
            log.error(f"HTTP error uploading media {media}: {e}")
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
        timeout[aiohttp.ClientTimeout]: Optional timeout, defaults to 10s total / 5s connect
    """
    if token is None:
        raise ValueError("Token not provided")
    if media_id is None:
        raise ValueError("Media id not provided")

    headers = build_headers(token)
    url = f"{_graph_url(base_url)}/{media_id}"
    effective_timeout = timeout or DEFAULT_TIMEOUT

    async def do_delete(sess: aiohttp.ClientSession) -> Union[Dict[Any, Any], None]:
        log.info(f"Deleting media {media_id}")
        try:
            async with sess.delete(url, headers=headers, timeout=effective_timeout) as r:
                if r.status == 200:
                    log.info(f"Media {media_id} deleted")
                    return await r.json()
                log.info(f"Error deleting media {media_id}")
                log.info(f"Status code: {r.status}")
                try:
                    response_body = await r.json()
                    log.info(f"Response: {response_body}")
                except Exception:
                    response_body = await r.text()
                    log.info(f"Response (text): {response_body}")
                return None
        except aiohttp.ClientError as e:
            log.error(f"HTTP error deleting media {media_id}: {e}")
            return None

    if session is not None:
        return await do_delete(session)
    async with aiohttp.ClientSession() as temp_session:
        return await do_delete(temp_session)


async def query_media_url(media_id: str,
                          token: str,
                          base_url: str | None = None,
                          session: Optional[aiohttp.ClientSession] = None,
                          timeout: Optional[aiohttp.ClientTimeout] = None,
                          wamid: str | None = None) -> str:
    """
    Query media url from media id obtained either by manually uploading media or received media.

    Args:
        media_id[str]: Media id of the media
        token[str]: The Meta Access Token
        base_url[str]: Graph API base URL, defaults to Meta's
        session[aiohttp.ClientSession]: Optional session for connection pooling
        timeout[aiohttp.ClientTimeout]: Optional timeout, defaults to 10s total / 5s connect
        wamid[str]: Optional message id for structured error logging

    Returns:
        str: Media url

    Raises:
        WhatsAppMediaError: On HTTP errors, timeout, missing/invalid response
    """
    if media_id is None:
        raise ValueError("Media id not provided")
    if token is None:
        raise ValueError("Token not provided")

    headers = build_headers(token)
    url = f"{_graph_url(base_url)}/{media_id}"
    effective_timeout = timeout or DEFAULT_TIMEOUT

    async def do_query(sess: aiohttp.ClientSession) -> str:
        log.info(f"Querying media url for {media_id}")
        try:
            async with sess.get(url, headers=headers, timeout=effective_timeout) as r:
                if r.status == 200:
                    try:
                        data = await r.json()
                    except Exception as e:
                        raise WhatsAppMediaError(
                            "Invalid JSON response from Graph API",
                            media_id=media_id,
                            status_code=r.status,
                            reason="json_decode_error",
                            wamid=wamid,
                        ) from e

                    if "url" not in data:
                        raise WhatsAppMediaError(
                            "Graph API response missing 'url' field",
                            media_id=media_id,
                            status_code=r.status,
                            reason="missing_url_field",
                            response_body=data,
                            wamid=wamid,
                        )

                    log.info(f"Media url queried for {media_id}")
                    return data["url"]

                try:
                    response_body = await r.json()
                except Exception:
                    response_body = await r.text()

                log.warning(f"Media url query failed for {media_id}: status={r.status}")
                raise WhatsAppMediaError(
                    f"Graph API returned HTTP {r.status}",
                    media_id=media_id,
                    status_code=r.status,
                    reason=f"http_{r.status}",
                    response_body=response_body,
                    wamid=wamid,
                )

        except (aiohttp.ServerTimeoutError, asyncio.TimeoutError) as e:
            raise WhatsAppMediaError(
                "Media lookup timed out",
                media_id=media_id,
                reason="timeout",
                wamid=wamid,
            ) from e
        except aiohttp.ClientError as e:
            raise WhatsAppMediaError(
                f"HTTP client error: {e}",
                media_id=media_id,
                reason="client_error",
                wamid=wamid,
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
                         timeout: Optional[aiohttp.ClientTimeout] = None,
                         wamid: str | None = None,
                         media_id: str | None = None) -> str:
    """
    Download media from media url obtained either by manually uploading media or received media.

    Args:
        media_url[str]: Media url of the media
        mime_type[str]: Mime type of the media
        file_path[str]: Path of the file to be downloaded to. Default is "temp"
                        Do not include the file extension. It will be added automatically.
        token[str]: The Meta Access Token
        session[aiohttp.ClientSession]: Optional session for connection pooling
        timeout[aiohttp.ClientTimeout]: Optional timeout, defaults to 10s total / 5s connect
        wamid[str]: Optional message id for structured error logging
        media_id[str]: Optional media id for structured error logging

    Returns:
        str: Downloaded file path

    Raises:
        WhatsAppMediaError: On HTTP errors, timeout, or file write failure
    """
    if media_url is None:
        raise ValueError("Media url not provided")
    if mime_type is None:
        raise ValueError("Mime type not provided")
    if token is None:
        raise ValueError("Token not provided")

    headers = build_headers(token)
    effective_timeout = timeout or DEFAULT_TIMEOUT

    async def do_download(sess: aiohttp.ClientSession) -> str:
        try:
            async with sess.get(media_url, headers=headers, timeout=effective_timeout) as r:
                if r.status != 200:
                    try:
                        response_body = await r.text()
                    except Exception:
                        response_body = None
                    raise WhatsAppMediaError(
                        f"Media download failed with HTTP {r.status}",
                        media_id=media_id,
                        status_code=r.status,
                        reason=f"http_{r.status}",
                        response_body=response_body,
                        wamid=wamid,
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
                    log.error(f"Error writing media to {save_file_here}: {e}")
                    raise WhatsAppMediaError(
                        f"Failed to write media file: {e}",
                        media_id=media_id,
                        reason="file_write_error",
                        wamid=wamid,
                    ) from e

        except (aiohttp.ServerTimeoutError, asyncio.TimeoutError) as e:
            raise WhatsAppMediaError(
                "Media download timed out",
                media_id=media_id,
                reason="timeout",
                wamid=wamid,
            ) from e
        except aiohttp.ClientError as e:
            raise WhatsAppMediaError(
                f"HTTP client error during download: {e}",
                media_id=media_id,
                reason="client_error",
                wamid=wamid,
            ) from e

    if session is not None:
        return await do_download(session)
    async with aiohttp.ClientSession() as temp_session:
        return await do_download(temp_session)
