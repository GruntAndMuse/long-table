FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY db.py app.py farkle_engine.py changelog.md ./
COPY templates ./templates
COPY static ./static
RUN useradd --system --no-create-home lt && chown -R lt:lt /srv
USER lt
EXPOSE 8000
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "4", "app:app"]
