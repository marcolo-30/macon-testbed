# PLACEHOLDER: copia aquí tu código MACON (agent/macon/...) y ajusta el CMD.
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
CMD ["python", "-m", "macon"]
