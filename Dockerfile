# Checkout with idempotency, inventory, signed webhooks (fake provider). Stdlib only, so the image is just Python + source.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1 \
    CHECKOUT_HOST=0.0.0.0 \
    CHECKOUT_PORT=8080 \
    CHECKOUT_DB_PATH=/data/app.db
COPY pyproject.toml README.md ./
COPY src ./src
RUN useradd --create-home appuser && mkdir -p /data && chown appuser /data
RUN chmod -R a+rX /app
USER appuser
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request,os; urllib.request.urlopen('http://127.0.0.1:'+os.environ['CHECKOUT_PORT']+'/health')"
CMD ["python", "-m", "ecommerce_checkout_service", "serve"]
