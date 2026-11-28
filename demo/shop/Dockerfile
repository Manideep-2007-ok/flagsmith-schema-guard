FROM python:3.12-slim
RUN pip install --no-cache-dir 'flagsmith>=5,<7'
WORKDIR /app
COPY app.py .
ENV PYTHONUNBUFFERED=1
EXPOSE 8090
CMD ["python", "app.py"]
