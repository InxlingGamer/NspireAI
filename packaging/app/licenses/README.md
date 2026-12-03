# Supplemental license texts

The installed PySide6-Essentials metadata lists LGPL-3.0-only among its license
alternatives, but its wheel's license directory contains only the commercial
license notice. The installed PyMuPDF COPYING contains only its dual-license
summary. To accompany those summaries with full license terms, the release
notice generator appends these verbatim upstream texts:

- `LGPL-3.0.txt`: Qt's
  [LICENSES/LGPL-3.0-only.txt](https://github.com/qt/qtbase/blob/2e2ea39c38a2ebb83f23b70faa4816c4a4e79912/LICENSES/LGPL-3.0-only.txt).
- `AGPL-3.0.txt`: PyMuPDF's
  [COPYING](https://github.com/pymupdf/PyMuPDF/blob/8000aabad344a3e7d76a2b0acc0358c739cda0bb/COPYING).

These revisions verify the license texts, not a correspondence between those
upstream source revisions and the installed binary wheels. The actual bundled
versions and license declarations come from the build interpreter's metadata.
