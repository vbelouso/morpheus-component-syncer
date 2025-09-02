FROM registry.access.redhat.com/ubi9/python-312:9.6

USER 0

RUN curl -LsSf https://astral.sh/uv/install.sh | sh

COPY pyproject.toml .
COPY src/ ./src/

RUN chown -R 1001:0 $HOME

USER 1001

RUN uv pip install .

CMD ["python", "src/main.py"]