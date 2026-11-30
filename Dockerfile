FROM python:3.15

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /code

COPY ./requirements.txt /code/requirements.txt

RUN pip install --no-cache-dir --upgrade -r /code/requirements.txt

COPY . /code

EXPOSE 8000

# The API by default; Compose runs the worker and scheduler from this same image.
CMD ["hypercorn", "app.main:app", "--bind", "0.0.0.0:8000"]
