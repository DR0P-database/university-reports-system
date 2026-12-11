FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY tools/data-seeder/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY shared ./shared
COPY tools/data-seeder/seeder.py ./seeder.py

ENTRYPOINT ["python", "seeder.py"]
CMD ["seed"]
