FROM python:3.11-slim

WORKDIR /app

# Cài đặt các gói hệ thống cần thiết cho OpenCV, PyMuPDF và xử lý ảnh
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender-dev \
    libgl1 \
    && rm -rf /var/lib/apt/lists/*

# Tạo user non-root UID 1000 theo chuẩn Hugging Face Spaces
RUN useradd -m -u 1000 user

# Cài đặt Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Sao chép toàn bộ mã nguồn và cấp quyền ghi cho user
COPY --chown=user:user . /app
RUN mkdir -p /app/data /app/downloads /app/uploads /app/uploads/cabin /app/data/backups \
    && chown -R user:user /app

USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH \
    PORT=7860 \
    PYTHONUNBUFFERED=1

EXPOSE 7860

CMD ["sh", "-c", "gunicorn -c gunicorn.conf.py -b 0.0.0.0:${PORT:-7860} app:app"]
