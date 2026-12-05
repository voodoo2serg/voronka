"""Private copies on the existing media volume; never publish bot download URLs."""
import os,re,shutil
from pathlib import Path
import httpx
from app import media
from app.channels import credential, result
from app.telegram_http import request as telegram_request, stream as telegram_stream

MAX_BYTES=20_000_000


def download(connection,item_id,index,attachment):
    if attachment.get('size') and attachment['size']>MAX_BYTES:raise ValueError('file_too_large')
    token=credential(connection.token_env)
    folder=media.ROOT/'telegram-capture'/item_id
    folder.mkdir(parents=True,exist_ok=True)
    if shutil.disk_usage(folder).free < media.MIN_FREE:raise ValueError('media_disk_full')
    path=folder/(str(index)+'.bin');temporary=folder/(str(index)+'.part')
    try:
        with httpx.Client(timeout=httpx.Timeout(30,connect=5),follow_redirects=False) as client:
            data=result(telegram_request(client.post,f'https://api.telegram.org/bot{token}/getFile',json={'file_id':attachment['file_id']}),'telegram')['result']
            remote=data.get('file_path','')
            if not re.fullmatch(r'[A-Za-z0-9_./-]{1,250}',remote) or '..' in remote.split('/'):raise ValueError('invalid_file_path')
            if data.get('file_size',0)>MAX_BYTES:raise ValueError('file_too_large')
            size=0
            with telegram_stream(client,'GET',f'https://api.telegram.org/file/bot{token}/{remote}') as response:
                response.raise_for_status()
                with temporary.open('wb') as out:
                    for chunk in response.iter_bytes(65536):
                        size+=len(chunk)
                        if size>MAX_BYTES:raise ValueError('file_too_large')
                        out.write(chunk)
        os.replace(temporary,path)
        return {'state':'ready','path':str(path.relative_to(media.ROOT)),'downloaded_size':size}
    finally:
        if temporary.exists():temporary.unlink()


def local(attachment):
    relative=attachment.get('path')
    if not relative:raise FileNotFoundError()
    p=(media.ROOT/relative).resolve()
    if not p.is_relative_to((media.ROOT/'telegram-capture').resolve()) or not p.is_file():raise FileNotFoundError()
    return p
