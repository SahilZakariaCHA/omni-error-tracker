# The sample app: a small Django project that uses the catcher as a real Omni app would.
# Built from the repository root: docker build -f e2e/sample_app/Dockerfile .
FROM python:3.12.16-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
# Under a made-up patient's home folder, with the virtualenv inside the project, because reports
# must hold neither (two of the contract's fake-PHI cases).
RUN useradd --uid 10002 --user-group --create-home --home-dir /home/jane.testpatient \
            --shell /usr/sbin/nologin sample
WORKDIR /home/jane.testpatient/app
RUN python -m venv .venv
ENV PATH=/home/jane.testpatient/app/.venv/bin:$PATH

COPY e2e/sample_app/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt

# The requirement line from catcher/README.md, with this checkout in place of the git URL.
COPY catcher/pyproject.toml catcher/README.md /tmp/catcher/
COPY catcher/src /tmp/catcher/src
RUN pip install "omni-error-catcher @ file:///tmp/catcher"

COPY e2e/sample_app/app ./
# Outside the project and every import root.
COPY e2e/sample_app/scratch /home/jane.testpatient/scratch

USER 10002:10002
EXPOSE 8000
# Two sync workers, a kind the catcher supports. The admin socket is off: nothing uses it, and
# the image is read-only.
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--no-control-socket", "sample_site.wsgi"]
