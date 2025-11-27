import asyncio
import time
from os import path as ospath
from aiofiles import open as aiopen
from aiofiles.os import path as aiopath, remove as aioremove
from aiohttp import ClientSession
import libtorrent as lt
from config import LOGS
from bot.core.func_utils import handle_logs
from pathlib import Path


class TorDownloader:
    def __init__(self, path="downloads"):
        self._downdir = path
        self._torpath = "torrents"

    @handle_logs
    async def download(self, torrent: str, name: str = None) -> str | None:
        # Ensure download directory exists
        if not await aiopath.isdir(self._downdir):
            await asyncio.to_thread(Path(self._downdir).mkdir, parents=True, exist_ok=True)

        if torrent.startswith("magnet:"):
            return await self._monitored_download("magnet", torrent, name)
        elif torfile := await self._get_torfile(torrent):
            return await self._monitored_download("file", torfile, name)
        else:
            LOGS.error("[TorDownloader] Invalid torrent or failed to fetch.")
            return None

    async def _monitored_download(self, mode: str, data: str, name: str = None) -> str | None:
        ses = None
        try:
            # Run blocking libtorrent setup in a thread
            def setup_torrent():
                nonlocal ses
                ses = lt.session()
                ses.listen_on(0, 0)

                if mode == "magnet":
                    params = lt.parse_magnet_uri(data)
                else:
                    info = lt.torrent_info(data)
                    params = lt.add_torrent_params()
                    params.ti = info
                    params.save_path = self._downdir

                params.save_path = self._downdir
                handle = ses.add_torrent(params)
                return ses, handle

            ses, handle = await asyncio.to_thread(setup_torrent)

            LOGS.info(f"[TorDownloader] Downloading {name or 'unknown'}...")

            # Wait for metadata (non-blocking)
            start_time = time.time()
            while not handle.status().has_metadata:
                if time.time() - start_time > 60:  # Timeout for metadata
                    LOGS.error("[TorDownloader] Metadata timeout.")
                    return None
                await asyncio.sleep(1)

            # Wait for download to complete
            last_checked = time.time()
            max_idle = 600  # 10 minutes

            while not handle.status().is_seeding:
                s = handle.status()

                # Check progress / idle
                if s.download_rate == 0 and s.progress < 1.0:
                     if time.time() - last_checked > max_idle:
                        LOGS.error("[TorDownloader] Dead torrent — no progress for 10 mins.")
                        return None
                else:
                    last_checked = time.time()

                await asyncio.sleep(5) # Check every 5 seconds

            LOGS.info(f"[TorDownloader] Download completed: {handle.status().name}")
            return ospath.join(self._downdir, name or handle.status().name)

        except Exception as e:
            LOGS.error(f"[TorDownloader] Monitored download failed: {e}")
            return None

    @handle_logs
    async def _get_torfile(self, url: str) -> str | None:
        if not await aiopath.isdir(self._torpath):
            await asyncio.to_thread(Path(self._torpath).mkdir, parents=True, exist_ok=True)

        tor_name = url.split("/")[-1]
        save_path = ospath.join(self._torpath, tor_name)

        try:
            async with ClientSession() as session:
                async with session.get(url) as resp:
                    if resp.status == 200:
                        async with aiopen(save_path, "wb") as f:
                            async for chunk in resp.content.iter_any():
                                await f.write(chunk)
                        return save_path
                    else:
                        LOGS.error(f"[TorDownloader] Failed to download torrent file, status: {resp.status}")
        except Exception as e:
            LOGS.error(f"[TorDownloader] Error fetching .torrent file: {e}")

        return None
