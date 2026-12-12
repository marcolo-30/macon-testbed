# hello: example app using the MACON SDK. Build context: apps/ (it copies apps/sdk/python):
#   docker build -f apps/examples/hello/Dockerfile -t hello:dev apps
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY sdk/python/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY sdk/python/macon_app.py sdk/python/qoswindow.py examples/hello/app.py ./
EXPOSE 8080
CMD ["python", "app.py"]
