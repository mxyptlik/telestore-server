# --- Stage 1: Build Frontend ---
FROM node:22-slim AS frontend-builder
WORKDIR /app/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
ARG VITE_GOOGLE_CLIENT_ID
ENV VITE_GOOGLE_CLIENT_ID=$VITE_GOOGLE_CLIENT_ID
ARG VITE_REPOSITORY_URL
ENV VITE_REPOSITORY_URL=$VITE_REPOSITORY_URL
RUN npm run build

# --- Stage 2: Build Backend ---
FROM python:3.11-slim-trixie AS backend-deps
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
WORKDIR /app

# Use matching PostgreSQL tools so backups can be restored to the same server major.
ARG POSTGRES_MAJOR=16
ADD --chmod=0644 https://www.postgresql.org/media/keys/ACCC4CF8.asc /usr/share/keyrings/postgresql-archive-keyring.asc
RUN printf '%s\n' 'deb [signed-by=/usr/share/keyrings/postgresql-archive-keyring.asc] https://apt.postgresql.org/pub/repos/apt trixie-pgdg main' > /etc/apt/sources.list.d/pgdg.list
RUN apt-get update && apt-get install -y --no-install-recommends \
    "postgresql-client-${POSTGRES_MAJOR}" \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# Install Python dependencies.
COPY requirements.txt /app/
RUN pip install --upgrade pip && pip install -r requirements.txt

# Replace the setuptools version inherited from the base image.
RUN pip install 'setuptools==84.1.0' && pip check

FROM backend-deps AS runtime

# Copy backend project
COPY . /app/

# Copy built frontend from Stage 1
COPY --from=frontend-builder /app/frontend/dist /app/frontend/dist

# Create necessary directories
RUN mkdir -p /app/staticfiles /app/sessions

# Expose port
EXPOSE 8000
CMD ["gunicorn", "TeleStore.wsgi:application", "--config", "deploy/gunicorn.conf.py", "--bind", "0.0.0.0:8000"]
