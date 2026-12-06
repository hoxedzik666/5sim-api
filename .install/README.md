# Instalacja i uruchomienie

## Wymagania
- Docker
- Docker Compose

## Uruchomienie

1. Przejdź do katalogu projektu:
   ```bash
   cd /path/to/5sim-api
   ```
2. Zbuduj i uruchom kontenery:
   ```bash
   docker compose up --build
   ```

## Endpoints
- `GET /` - stan aplikacji, status Redis i PostgreSQL
- `GET /products` - przyklad zapytania do 5SIM z użyciem `client.guest.get_products`
- `GET /telethon` - wersja zainstalowanego Telethona

## Uwaga
- Klucz API jest zapisany w `.env` jako `API_KEY`.
- Redis używa standardowego portu `6379`.
- PostgreSQL działa jako kontener `db` z bazą `appdb`.
