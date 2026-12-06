from app import create_app

app = create_app()

if __name__ == "__main__":  # development only; production uses gunicorn
    app.run(host=app.config.get("DEV_HOST", "127.0.0.1"), port=5000)
