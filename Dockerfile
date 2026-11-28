FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000
WORKDIR /app
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock && useradd --create-home --uid 10001 examdesk
COPY backend/ ./backend/
COPY manage.py ./
COPY assets/*data.json ./assets/
COPY deployment/start-api.sh ./start-api.sh
RUN chmod 755 /app/start-api.sh
USER examdesk
EXPOSE 8000
CMD ["/app/start-api.sh"]
