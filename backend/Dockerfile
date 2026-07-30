FROM python:3.12-slim

WORKDIR /app
COPY . .

ENV HOST=0.0.0.0
ENV PORT=4000
ENV DATABASE_PATH=/data/pourlog.db

EXPOSE 4000
CMD ["python", "server.py"]
