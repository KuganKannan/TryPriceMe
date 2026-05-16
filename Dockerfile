FROM python:3.12-slim

WORKDIR /app

# Install Python dependencies first (separate layer for caching)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Install Chromium + all its system dependencies in one step
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN playwright install --with-deps chromium

# Copy application code
COPY . .

# Railway injects PORT; default to 8000 for local docker runs
EXPOSE 8000
CMD gunicorn --bind "0.0.0.0:${PORT:-8000}" --workers 1 --timeout 120 --keep-alive 5 app:app
