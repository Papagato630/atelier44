FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY atelier ./atelier
RUN useradd --create-home --uid 1000 atelier
USER atelier
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/sante')"
CMD ["uvicorn", "atelier.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
