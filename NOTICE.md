# NspireAI notices and credits

Original work: **NspireAI by TypeThe0ry**, <https://github.com/TypeThe0ry/NspireAI>,
licensed under GPL-3.0. See [LICENSE](LICENSE). Upstream copyright remains with
its respective authors.

**Windows + ChatGPT edition. Modified by InxlingGamer since October 2026**

Copyright (C) 2026 InxlingGamer for this fork's changes. This prominent notice
records modifications under GPLv3 section 5(a). The fork adds the Windows host
via TI's NavNet stack, OS 6.4.0.74 support, the ChatGPT sign-in backend, the
desktop app, context packs, and word suggestions. These changes are GPL-3.0.
Source: <https://github.com/InxlingGamer/NspireAI>.

## Third-party components

The release's `THIRD-PARTY-LICENSES.txt` contains installed package metadata,
license texts, interpreter notices, font notices, and the notices below.
Dependencies retain their own licenses; this notice does not relicense them.
Versions below describe the inspected app-build environment, not future builds.

| Component | License verified from source | Project / source |
| --- | --- | --- |
| Stock Ndless r2022 binaries in `third_party/ndless-r2022/` | Mozilla Public License 1.1; exact r2022 copy in [LICENSE-MPL-1.1.html](third_party/ndless-r2022/LICENSE-MPL-1.1.html) | Source for these binaries: <https://github.com/ndless-nspire/Ndless/tree/r2022>, tag commit `b88e4af2f74f10f3b28c9f7290a79de8fd9108b8` (verified with `git ls-remote --tags`) |
| openai 3.61.0 | Apache-2.0 (package metadata) | <https://github.com/openai/openai-python> |
| Pillow 12.3.0 | MIT-CMU (package metadata; see its full license for bundled libraries) | <https://github.com/python-pillow/Pillow> |
| matplotlib 3.11.2 | Matplotlib license agreement, with historical and bundled-component notices (package LICENSE; metadata classifies it as Python Software Foundation License) | <https://github.com/matplotlib/matplotlib> |
| numpy 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 (package metadata; bundled notices also apply) | <https://github.com/numpy/numpy> |
| PyMuPDF 1.28.2 | GNU AFFERO GPL 3.0 or Artifex Commercial License (package metadata and COPYING) | <https://github.com/pymupdf/pymupdf> |
| ddgs 9.16.1 | MIT (package metadata) | <https://github.com/deedy5/ddgs> |
| PyJWT 2.15.1 | MIT (package metadata) | <https://github.com/jpadilla/pyjwt> |
| truststore 0.10.5 | MIT (package metadata) | <https://github.com/sethmlarson/truststore> |
| PySide6-Essentials / Shiboken6 6.12.1 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only (package metadata); Qt used under LGPL-3.0 | <https://code.qt.io/cgit/pyside/pyside-setup.git/>; Qt source: <https://download.qt.io/official_releases/qt/> (bundled Qt 6.12.1) |
| PyInstaller 6.22.3 bootloader and related embedded files | GPL version 2 or later with the Bootloader Exception; runtime hooks/modules have separate terms, reproduced from installed `COPYING.txt` | <https://github.com/pyinstaller/pyinstaller> |
| CPython | Python Software Foundation License Version 2 and historical/bundled notices, from the build interpreter's `LICENSE.txt` | <https://www.python.org> |
| matplotlib DejaVu fonts | Bitstream Vera permission terms, public-domain DejaVu changes, and Arev permission terms; from installed `LICENSE_DEJAVU` | <https://github.com/matplotlib/matplotlib> (`mpl-data/fonts/ttf/LICENSE_DEJAVU`) |
| matplotlib STIX fonts | SIL Open Font License 1.1; from installed `LICENSE_STIX`, including matplotlib's OTF-to-TTF conversion notice | <https://github.com/matplotlib/matplotlib> (`mpl-data/fonts/ttf/LICENSE_STIX`) |
| wordfreq 3.1.1 by Robyn Speer | code Apache-2.0, data CC BY-SA 4.0; used unmodified as a library | <https://github.com/rspeer/wordfreq> |

PyMuPDF's AGPL terms are separate from the fork's GPL notice. Preserve its
COPYING and corresponding source obligations when distributing it.
Transitive Python dependencies are identified from PyInstaller's actual Analysis
file and included in the generated release notice.

## wordfreq credits

The following is the exact License section from wordfreq's README as included
in the installed 3.1.1 wheel's METADATA (also checked against upstream README).
The wheel's LICENSE.txt contains the Apache notice but omits these data terms.
SUBTLEX is freely available data. The library and its English data are shipped
unmodified; the filtered suggestions cache is created only on the user's PC.

`wordfreq` is freely redistributable under the Apache license (see
`LICENSE.txt`), and it includes data files that may be
redistributed under a Creative Commons Attribution-ShareAlike 4.0
license (<https://creativecommons.org/licenses/by-sa/4.0/>).

`wordfreq` contains data extracted from Google Books Ngrams
(<http://books.google.com/ngrams>) and Google Books Syntactic Ngrams
(<http://commondatastorage.googleapis.com/books/syntactic-ngrams/index.html>).
The terms of use of this data are:

    Ngram Viewer graphs and data may be freely used for any purpose, although
    acknowledgement of Google Books Ngram Viewer as the source, and inclusion
    of a link to http://books.google.com/ngrams, would be appreciated.

`wordfreq` also contains data derived from the following Creative Commons-licensed
sources:

- The Leeds Internet Corpus, from the University of Leeds Centre for Translation
  Studies (<http://corpus.leeds.ac.uk/list.html>)

- Wikipedia, the free encyclopedia (<http://www.wikipedia.org>)

- ParaCrawl, a multilingual Web crawl (<https://paracrawl.eu>)

It contains data from OPUS OpenSubtitles 2018
(<http://opus.nlpl.eu/OpenSubtitles.php>), whose data originates from the
OpenSubtitles project (<http://www.opensubtitles.org/>) and may be used with
attribution to OpenSubtitles.

It contains data from various SUBTLEX word lists: SUBTLEX-US, SUBTLEX-UK,
SUBTLEX-CH, SUBTLEX-DE, and SUBTLEX-NL, created by Marc Brysbaert et al.
(see citations below) and available at
<http://crr.ugent.be/programs-data/subtitle-frequencies>.

I (Robyn Speer) have obtained permission by e-mail from Marc Brysbaert to
distribute these wordlists in wordfreq, to be used for any purpose, not just
for academic use, under these conditions:

- Wordfreq and code derived from it must credit the SUBTLEX authors.
- It must remain clear that SUBTLEX is freely available data.

These terms are similar to the Creative Commons Attribution-ShareAlike license.

Some additional data was collected by a custom application that watches the
streaming Twitter API, in accordance with Twitter's Developer Agreement &
Policy. This software gives statistics about words that are commonly used on
Twitter; it does not display or republish any Twitter content.

## Source code for third-party components

```text
Download the corresponding source for the bundled versions from:
PyMuPDF 1.28.2: https://files.pythonhosted.org/packages/a3/fb/b6761fa2d5266f2cdb24c3b91f4023070ab7848381417678e7a289a1d52a/pymupdf-1.28.2.tar.gz
  SHA256: 5e0be7908a715aa20333caddd73f1d6f01e4cd0c26e869fa2dd0b7f344da2249
  Verified from: https://pypi.org/pypi/PyMuPDF/1.28.2/json
PyInstaller 6.22.3: https://files.pythonhosted.org/packages/63/41/f90302845945abd4ed647933ff5ee7c6ac93983187be67f897b6cb613331/pyinstaller-6.22.3.tar.gz
  SHA256: 05eb2f5615503e72939a7224d68b4aff572c6b0438ee4a17d0a4b481f399362d
  Verified from: https://pypi.org/pypi/PyInstaller/6.22.3/json
PySide6 / shiboken6 6.12.1: https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz
  Verified from: https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/
Qt 6.12.1: https://download.qt.io/official_releases/qt/6.12/6.12.1/single/qt-everywhere-src-6.12.1.tar.xz
  Verified from: https://download.qt.io/official_releases/qt/6.12/6.12.1/single/
Ndless r2022: https://github.com/ndless-nspire/Ndless/tree/r2022
  Tag commit: b88e4af2f74f10f3b28c9f7290a79de8fd9108b8
  Verified with git ls-remote --tags https://github.com/ndless-nspire/Ndless.git r2022
The fork's own complete source is the GitHub repository at the tag matching
the release version (for example v2.1.0):
  https://github.com/InxlingGamer/NspireAI
GPLv3 section 13 permits combining GPL-3.0 code with AGPL-3.0 PyMuPDF:
  "permission to link or combine any covered work with a work licensed"
  (LICENSE section 13; the following line specifies GNU AGPL version 3.)
The AGPL special requirements apply to the combination as section 13 states.
```

## TI software and trademarks

NspireAI calls TI's NavNet libraries from the user's own TI-Nspire CX CAS Student
Software installation at run time. No TI file is included: no `navnet.jar`,
`navnet.dll`, or TI Java runtime is shipped.

TI-Nspire and Texas Instruments are trademarks of Texas Instruments. ChatGPT and
OpenAI are trademarks of OpenAI. NspireAI is not affiliated with or endorsed by
either Texas Instruments or OpenAI.
