# Cloudy scanner (D-178, D-183): the scanner worker and its OCR service, two containers from one image.
# Base: the OCRmyPDF image pinned by digest (OCRmyPDF 17, Tesseract 5.5, img2pdf), as the Cloudy Scan Bridge,
# plus Tesseract's Arabic data and zxing-cpp (Apache-2.0, Alpine's build for this Python; the venv sees system
# packages) for the separator sheet (D-200; only the OCR service's detector imports it). The worker only uses
# Python's standard library.
FROM jbarlow83/ocrmypdf-alpine@sha256:5d4686e2192e9d4cdb64458b2f3b18e1a40fb2c7862b239cd7f7ea94a977dc4c
USER root
RUN apk add --no-cache tesseract-ocr-data-ara=5.5.2-r0 zxing-cpp=2.3.0-r3 py3-zxing-cpp=2.3.0-r3 \
	&& tesseract --list-langs | grep -qx ara \
	&& /app/.venv/bin/python -c "import zxingcpp, PIL"
COPY cloudy_scanner.py ocr_runner.py separator.py /opt/cloudy/
# The spool's mount point, owned by the worker's user (a new named volume takes this ownership).
RUN mkdir -p /spool && chown app:app /spool && chmod 0700 /spool
USER app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ENTRYPOINT ["python3", "/opt/cloudy/cloudy_scanner.py"]
