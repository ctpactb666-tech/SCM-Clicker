FROM python:3.11-slim

WORKDIR /app

# PostgreSQL client and build dependencies for psycopg2.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev gcc python3-dev postgresql-client fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN python -m pip install --no-cache-dir -r /app/requirements.txt \
    && python -c "import aiogram, dotenv; print('aiogram:', aiogram.__version__)"

COPY . /app

# Reject syntax errors during image build, before Bothost starts the bot.
# This catches accidental unclosed calls in handlers.py and other entrypoints.
RUN python -m py_compile /app/bot.py /app/handlers.py /app/collector_config.py /app/keyboards.py /app/collection_announcements.py /app/roulette.py /app/roulette_bot.py /app/roulette_features.py /app/game_contributions.py /app/account_sanction.py /app/guest_usage.py /app/guest_usage_admin.py /app/security_cases.py

# Persist application data through the configured Bothost volume.
ENV DATA_DIR=/app/data
RUN mkdir -p /app/data

CMD ["python", "bot.py"]
