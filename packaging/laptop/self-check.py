"""Offline imports and actual renderer/mathtext check. No USB or auth calls."""
import importlib
import os
from pathlib import Path
import uuid
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for name in ('bridge.bridge', 'bridge.pagehost', 'bridge.render', 'bridge.imagecodec',
             'bridge.chatgpt_auth', 'bridge.chatgpt_backend', 'bridge.webtools',
             'bridge.wordcomplete', 'bridge.winhost', 'matplotlib', 'PIL', 'numpy', 'jwt', 'truststore',
             'pymupdf'):
    importlib.import_module(name)
from bridge import render
from bridge.wordcomplete import BASE_PATH
assert BASE_PATH.is_file(), 'word list missing: ' + str(BASE_PATH)
target = Path(os.environ['NSPIREAI_HOME']) / ('setup-render-' + uuid.uuid4().hex + '.png')
try:
    # render_markdown falls back silently on math errors. Count successful real
    # mathtext calls so a plain-text fallback cannot pass this check.
    original = render._mathtext_box
    successes = []
    def checked(*args, **kwargs):
        box = original(*args, **kwargs)
        successes.append(box)
        return box
    with patch.object(render, '_mathtext_box', checked):
        image = render.render_markdown(r'$x = \frac{-b+\sqrt{b^2-4ac}}{2a}$')
    assert successes, 'LaTeX fell back instead of using mathtext'
    image.save(target)
    assert target.stat().st_size > 100
finally:
    target.unlink(missing_ok=True)
print('[OK] Imports and LaTeX render passed (real mathtext, temporary PNG).')
