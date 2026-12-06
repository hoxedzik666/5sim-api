# Instalacja na Windows

## Wymagania
- Python 3.13+ z `pip`
- Docker
- Docker Compose

## Instalacja zależności Python

1. Otwórz PowerShell w katalogu projektu.
2. Uruchom:
   ```powershell
   python -m pip install --upgrade pip
   python -m pip install --no-cache-dir -r requirements.txt
   ```

## Uruchomienie kontenerów

```powershell
docker compose up --build
```
