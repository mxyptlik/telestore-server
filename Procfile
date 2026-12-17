web: python manage.py migrate && python manage.py collectstatic --noinput && python -m gunicorn TeleStore.wsgi:application --config deploy/gunicorn.conf.py --bind 0.0.0.0:$PORT
worker: celery -A TeleStore worker -Q celery -l info --concurrency=2
sessionworker: celery -A TeleStore worker -Q ${TELEGRAM_SESSION_QUEUE:-telegram-session} -P threads -c ${TELEGRAM_SESSION_TRANSFER_CONCURRENCY:-2} -l info
beat: celery -A TeleStore beat -l info
