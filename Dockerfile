FROM python:3.15

WORKDIR /code

COPY ./requirements.txt /code/requirements.txt

RUN pip install --no-cache-dir --upgrade -r /code/requirements.txt

COPY . /code

CMD ["hypercorn", "app.main:app", "--bind", "0.0.0.0:80"]
