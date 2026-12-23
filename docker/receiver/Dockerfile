# The tracker's server side. Built from the repository root, because it needs tracker/ and the
# contract files: docker build -f docker/receiver/Dockerfile .
# It starts the receiver; migrations and admin commands run in the same image.
FROM python:3.12.16-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN useradd --system --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin tracker

# Dependencies in their own layer, so a code change doesn't install them again.
COPY tracker/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt && rm /tmp/requirements.txt

# The tracker finds the contract beside itself, as in the repository (CONTRACT_V1_DIR).
COPY contract/v1 /srv/contract/v1
COPY tracker /srv/tracker

WORKDIR /srv/tracker
USER 10001:10001
EXPOSE 8000
# gunicorn reads ./gunicorn.conf.py, which names the application but no address. Without --bind
# it would listen on 127.0.0.1, which nothing outside the container can reach.
# Its admin socket is off: nothing uses it, and this user has no home folder to put it in.
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--no-control-socket"]
