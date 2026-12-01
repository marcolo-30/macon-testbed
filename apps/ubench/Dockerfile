# ubench: one image for every service of a graph; SERVICE and the graph choose the behaviour.
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY qoswindow.py ubench.py ./
EXPOSE 8080
CMD ["python", "ubench.py"]
