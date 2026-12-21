"""Rebuild illustrated guide assets from a static platform build and local UI fixtures."""

import argparse
import asyncio
import os
import re
import shutil
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit

from PIL import Image

FRONTEND = Path(__file__).resolve().parents[2]
GUIDE = FRONTEND / 'public/guide'


class Preview(SimpleHTTPRequestHandler):
    """Serve only built assets and the SPA. No application endpoints are forwarded."""

    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith(('/api/', '/v1/')):
            self.send_error(404)
            return
        if '.' not in path.split('/')[-1]:
            self.path = '/platform.html'
        super().do_GET()

    def log_message(self, *args):
        pass


async def render():
    sys.path.insert(0, str(FRONTEND / 'tests/browser'))
    import access
    import agent_api
    import agent_editor
    import agent_release
    import chat
    import knowledge
    import tasks

    for module in (chat, knowledge, tasks, access, agent_editor, agent_release, agent_api):
        await module.run()


def publish(staging):
    from guide_capture import FOCUS

    # Publish only after the entire set has passed its browser assertions.
    for page in sorted(GUIDE.glob('*/*.html')):
        original = page.read_text(encoding='utf-8')

        def dimensions(match):
            with Image.open(staging / match[2]) as image:
                return f'{match[1]} width="{image.width}" height="{image.height}" data-focus="{FOCUS[match[2]]}"'

        updated = re.sub(
            r'(<img src="../assets/tutorials/([a-z-]+\.webp)") width="\d+" height="\d+"(?: data-focus="[^"]+")?',
            dimensions,
            original,
        )
        if original != updated:
            page.write_text(updated, encoding='utf-8')
    for asset in staging.iterdir():
        shutil.copyfile(asset, GUIDE / 'assets/tutorials' / asset.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dist', type=Path, default=FRONTEND / 'dist')
    options = parser.parse_args()
    if not (options.dist / 'platform.html').is_file():
        parser.error('Run npm run build:platform before generating the guide.')
    with (
        TemporaryDirectory() as folder,
        ThreadingHTTPServer(('127.0.0.1', 0), partial(Preview, directory=str(options.dist.resolve()))) as preview,
    ):
        os.environ['PLATFORM_BROWSER_URL'] = f'http://127.0.0.1:{preview.server_port}'
        os.environ['DAIP_GUIDE_OUTPUT'] = folder
        staging = Path(folder)
        sample = '项目周会记录.txt'
        shutil.copyfile(GUIDE / 'assets/tutorials' / sample, staging / sample)
        Thread(target=preview.serve_forever, daemon=True).start()
        try:
            asyncio.run(render())
            publish(staging)
        finally:
            preview.shutdown()


if __name__ == '__main__':
    main()
