FROM registry.access.redhat.com/ubi9/python-312:9.6

USER 0

RUN curl -LsSf https://astral.sh/uv/install.sh | sh

COPY pyproject.toml .
COPY src/ ./src/

RUN GIT_LFS_SKIP_SMUDGE=1 uv pip install . && \
    chgrp -R 0 $APP_ROOT && chmod -R g+rwX $APP_ROOT && chown -R 1001:0 $APP_ROOT

USER 1001

CMD ["python", "src/main.py"]
