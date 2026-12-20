from loguru import logger as log
import aiohttp
import os
import mimetypes
from typing import Union, Dict, Any, Optional
from cel.connectors.whatsapp.constants import BASE_URL
from cel.connectors.whatsapp.utils import build_headers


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
                          timeout: Optional[aiohttp.ClientTimeout] = None) -> Union[str, None]:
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
    """
    assert media_id is not None, "Media id not provided"
    assert token is not None, "Token not provided"

    headers = build_headers(token)
    url = f"{_graph_url(base_url)}/{media_id}"
    effective_timeout = timeout or DEFAULT_TIMEOUT

    async def do_query(sess: aiohttp.ClientSession) -> Union[str, None]:
        log.info(f"Querying media url for {media_id}")
        async with sess.get(url, headers=headers, timeout=effective_timeout) as r:
            if r.status == 200:
                log.info(f"Media url queried for {media_id}")
                data = await r.json()
                return data["url"]
            log.info(f"Media url not queried for {media_id}")
            log.info(f"Status code: {r.status}")
            log.info(f"Response: {await r.json()}")
            return None

    if session is not None:
        return await do_query(session)
    async with aiohttp.ClientSession() as temp_session:
        return await do_query(temp_session)


async def download_media(media_url: str,
                         mime_type: str,
                         token: str,
                         file_path: str = "temp",
                         session: Optional[aiohttp.ClientSession] = None,
                         timeout: Optional[aiohttp.ClientTimeout] = None) -> Union[str, None]:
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
    """
    assert media_url is not None, "Media url not provided"
    assert mime_type is not None, "Mime type not provided"
    assert token is not None, "Token not provided"

    headers = build_headers(token)
    effective_timeout = timeout or DEFAULT_TIMEOUT

    async def do_download(sess: aiohttp.ClientSession) -> Union[str, None]:
        async with sess.get(media_url, headers=headers, timeout=effective_timeout) as r:
            content = await r.read()
            extension = mime_type.split("/")[1]
            save_file_here = None
            try:
                save_file_here = (
                    f"{file_path}.{extension}" if file_path else f"temp.{extension}"
                )
                with open(save_file_here, "wb") as f:
                    f.write(content)
                log.info(f"Media downloaded to {save_file_here}")
                return save_file_here
            except Exception as e:
                log.info(e)
                log.error(f"Error downloading media to {save_file_here}")
                return None

    if session is not None:
        return await do_download(session)
    async with aiohttp.ClientSession() as temp_session:
        return await do_download(temp_session)
