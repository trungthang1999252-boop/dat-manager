"""Cấu hình Gunicorn chuẩn cho Render Cloud: 1 worker đa luồng và khởi động dịch vụ nền đúng trong Worker PID."""

workers = 1
threads = 12
timeout = 95
graceful_timeout = 30
keepalive = 5


def post_worker_init(worker):
    import app as dat_app
    dat_app.ensure_worker_background_services()
