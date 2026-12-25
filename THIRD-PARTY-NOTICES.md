# Third-party notices

Cloudy's own code is licensed under the GNU Affero General Public License v3.0 only (see [LICENSE](LICENSE)).
Cloudy uses and, in its container images, redistributes software by others under their own licences. Their
copyright notices and licence texts are kept: in the source dependencies (`web/package-lock.json`,
`transfer/go.sum`, `tools/faces/requirements.txt`), inside each container image (the packages' own licence
files), and in the software bill of materials (SPDX) attached to every GitHub release.

This file summarises the components and the obligations Cloudy follows. It is not legal advice.

## Container images published by Cloudy

| Image | Base | Main third-party contents | Licences |
|---|---|---|---|
| `cloudy-server` | `frappe/base` v16.63.1 (Debian) | Frappe Framework v16.63.1, its Python packages (list: `python-packages-vX.Y.Z.txt` in each release), Node.js | Frappe: MIT. Python packages: mostly MIT, BSD, Apache-2.0, PSF; full list in the SBOM. Debian packages: their own licences (GPL, LGPL, MIT...) |
| `cloudy-edge` | `nginx` 1.30.8 (Alpine) | nginx; the Cloudy web app bundle (Nuxt, Vue, Nuxt UI, Tailwind CSS, MapLibre GL, pdf.js, socket.io client, ThumbHash) | nginx: BSD-2-Clause. Web bundle: MIT, ISC, BSD-3-Clause, Apache-2.0 (pdf.js), Zlib, MPL-2.0 (Lightning CSS, build-time) |
| `cloudy-transfer` | empty (`scratch`) | Go standard library, tusd v2.10.4, go.n16f.net/thumbhash, golang.org/x/exp, golang.org/x/image | Go and golang.org/x: BSD-3-Clause. tusd: MIT. go.n16f.net/thumbhash: ISC |
| `cloudy-media` | Alpine 3.22 | libvips 8.16 (+ libheif), FFmpeg 6.1, ExifTool 13.30; Intel media driver, Mesa Vulkan driver and Vulkan loader (used only when a GPU is passed to the container, which the package does not do) | libvips: LGPL-2.1-or-later. libheif: LGPL-3.0. FFmpeg (Alpine build): GPL-2.0-or-later with LGPL parts. ExifTool: Artistic or GPL. Intel media driver: MIT and BSD-3-Clause. Mesa: MIT. Vulkan loader: Apache-2.0 |
| `cloudy-office` | Alpine 3.22 | LibreOffice 25.2 (Writer, Calc, Impress), Liberation, DejaVu and Noto fonts | LibreOffice: MPL-2.0. Fonts: SIL OFL-1.1 (Liberation, Noto), Bitstream Vera / public domain (DejaVu) |
| `cloudy-translate` | `ghcr.io/ggml-org/llama.cpp` (pinned by digest) and Ubuntu | llama.cpp with ggml, Python, Ubuntu packages (exact list in the image's SBOM); Cloudy's worker uses only Python's standard library | llama.cpp and ggml: MIT. Python: PSF-2.0. Ubuntu packages: their own licences |
| `cloudy-scanner` | `jbarlow83/ocrmypdf-alpine` (OCRmyPDF's official Alpine image, pinned by digest) | OCRmyPDF, Tesseract OCR with its language data (Arabic added from Alpine), zxing-cpp with its Python binding (separator sheets, from Alpine), Ghostscript, img2pdf, pikepdf with qpdf, Pillow, NumPy (control sheets and the double-sided check), Python, other Alpine packages (exact list in the image's SBOM); Cloudy's scanner worker uses only Python's standard library | OCRmyPDF: MPL-2.0. Tesseract and its language data: Apache-2.0. zxing-cpp: Apache-2.0. Ghostscript: AGPL-3.0-or-later. img2pdf: LGPL-3.0-or-later. pikepdf: MPL-2.0. qpdf: Apache-2.0. Pillow: MIT-CMU (HPND). NumPy: BSD-3-Clause. Python: PSF-2.0. Alpine packages: their own licences |
| `cloudy-ml` | Python (Debian) | ONNX Runtime, NumPy, OpenCV headless, tokenizers, Pillow, RapidOCR, pyclipper, Shapely, python-bidi | MIT, BSD-3-Clause, Apache-2.0, HPND; python-bidi: LGPL-3.0 (unmodified library) |

These programs run as separate processes and are used unmodified. Cloudy does not link its own code to the
GPL components (FFmpeg, ExifTool, MariaDB, Ghostscript): they are invoked as separate programs or services.
OCRmyPDF and the MPL-2.0 and LGPL libraries of the scanner image are used unmodified, as published in the base
image; Cloudy's scanner code runs OCRmyPDF as a separate program.

**Source code of the GPL and LGPL components in Cloudy's images.** The images are built from the distribution
packages named above (exact versions in each image's SBOM). Their corresponding source code is published by
the distributions: Alpine Linux (`https://gitlab.alpinelinux.org/alpine/aports`, at the package versions listed)
and Debian (`https://sources.debian.org`), and by the upstream projects (for the scanner image's base:
`https://github.com/ocrmypdf/OCRmyPDF`). On request to diaa@hariri.ch, the
maintainer will also provide the corresponding source of those components for any published image, for at
least three years after that image's release.

## Images used but not published by Cloudy

Pulled from their publishers when you install Cloudy: MariaDB 11.8.9 (GPL-2.0, unmodified server), Valkey 9.1.4
(BSD-3-Clause), Caddy 2.11.9 (Apache-2.0, optional HTTPS).

## Fonts, icons and images in the web app

| Asset | Licence |
|---|---|
| Inter and Inter Tight (© The Inter Project Authors), Sora (© The Sora Project Authors), IBM Plex Sans Arabic (© IBM Corp.); `web/app/assets/fonts`, `@fontsource` | SIL Open Font License 1.1 (`web/app/assets/fonts/LICENCE-OFL.txt`) |
| Lucide icons (`@iconify-json/lucide`) | ISC |
| Map styles (`@protomaps/basemaps`) | BSD-3-Clause |
| World outlines (`world-atlas`, Natural Earth data) | ISC; Natural Earth: public domain |
| Cloudy, Lens and Drive logos and icons (`web/public`) | Part of Cloudy, under the repository licence |

## Optional downloads (not part of the release)

| Data | Downloaded by | Licence and obligation |
|---|---|---|
| SigLIP 2 ViT-B/16 (Google), ONNX export by the Immich project, revision `5f3fc291` | `./cloudy ml enable` | Apache-2.0: keep the notice |
| Gemma 4 E2B instruction model, 4 bit (Google), revision `675cff42` | `./cloudy translate enable` | Apache-2.0: keep the notice |
| PaddleOCR PP-OCRv5 mobile models, ONNX exports by RapidOCR v3.10.0 | `./cloudy ml enable` | Apache-2.0: keep the notice |
| GeoNames cities1000 and admin1 codes | `./cloudy places` | CC BY 4.0: attribution (shown in Lens) |
| OpenStreetMap vector tiles (Protomaps builds), if you install them | manual | ODbL 1.0 data: attribution "© OpenStreetMap" (shown on the map) |

### Face recognition

Cloudy Lens contains face-recognition code, but **no face model is distributed or downloaded by Cloudy**. The
only model it has been tested with (InsightFace `buffalo_l`) is licensed for non-commercial research use only,
so face recognition is disabled in this release. Replacing it with models whose licences permit
redistribution (for example OpenCV Zoo's YuNet and SFace) is planned; until then the feature stays off.

## Code not used

Cloudy contains no source files from Immich, Nextcloud or Frappe Drive (all AGPL-licensed projects it was compared with);
its features were implemented independently. The optional face worker (`tools/faces/cloudy_faces.py`, no model
shipped) follows the same published model pipeline as Immich's machine-learning service and uses InsightFace's
published face-alignment reference points (InsightFace code: MIT).

## llama.cpp and ggml (image `cloudy-translate`)

MIT License. Copyright (c) 2023-2026 The ggml authors

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation
files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy,
modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE,
ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
