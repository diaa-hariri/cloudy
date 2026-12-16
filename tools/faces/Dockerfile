# Lens ML workers: cloudy-faces (face detection and recognition), cloudy-clip (smart search) and cloudy-ocr
# (text in photos), ONNX Runtime, CPU. Models are mounted
# read-only from state/models (`cloudy.sh faces-models`); nothing is downloaded at run time.
FROM python@sha256:d7b6a37ac99f6b70421289ab39653d5afa3442dbf8da38fe9da1faed005561d8
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OMP_NUM_THREADS=1
COPY requirements.txt /opt/cloudy-faces/requirements.txt
RUN pip install --no-cache-dir --root-user-action=ignore --timeout 120 --retries 8 \
		-r /opt/cloudy-faces/requirements.txt \
	&& python -c "import cv2, numpy, onnxruntime; print(cv2.__version__, numpy.__version__, onnxruntime.__version__)" \
	&& python -c "import tokenizers, PIL; print(tokenizers.__version__, PIL.__version__)" \
	&& python -c "import rapidocr, bidi; print('rapidocr', rapidocr.__version__ if hasattr(rapidocr, '__version__') else 'ok')"
COPY cloudy_faces.py cloudy_clip.py cloudy_ocr.py /opt/cloudy-faces/
USER 1000:1000
ENTRYPOINT ["python3", "-I", "/opt/cloudy-faces/cloudy_faces.py"]
