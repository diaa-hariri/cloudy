# cloudy-translate (D-216): llama.cpp's server (MIT) and one small Python program from the standard library. The
# model is not in the image: `cloudy.sh translate-models` (or `cloudy-prod translate on`) downloads it once, checks
# it, and it is mounted read-only. Nothing is downloaded at run time.
FROM ghcr.io/ggml-org/llama.cpp@sha256:0bdbfe8a95b3dfb83830697b688eaf14dbd2ca890eab3eb88626d7d42e28d1e9 AS engine

FROM ubuntu@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
RUN apt-get update -qq \
	&& apt-get install -y -qq --no-install-recommends python3-minimal libpython3-stdlib libgomp1 libssl3t64 libstdc++6 zlib1g libzstd1 \
	&& rm -rf /var/lib/apt/lists/*
COPY --from=engine /app /app
ENV LD_LIBRARY_PATH=/app
RUN /app/llama-server --version
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CLOUDY_LLAMA_VERSION="llama.cpp b13709"
COPY cloudy_translate.py groceries.py /opt/cloudy-translate/
USER 1000:1000
ENTRYPOINT ["python3", "-I", "/opt/cloudy-translate/cloudy_translate.py"]
