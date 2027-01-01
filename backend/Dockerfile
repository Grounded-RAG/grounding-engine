FROM python:3.11-slim

WORKDIR /app

COPY pyproject.toml /app/pyproject.toml
COPY alembic.ini /app/alembic.ini
COPY alembic /app/alembic
COPY app /app/app
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir .

# Include the search models so the running container never has to download them.
ENV FASTEMBED_CACHE_PATH=/opt/models
RUN python -c "from app.core.local_embeddings import _dense_model, _keyword_model; _dense_model(); _keyword_model()"

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
