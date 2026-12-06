# Buyer text templates

## PGP bundle — English

Title: `<App name> <version> — decryption key`

```
You received the key that unlocks <App name> <version>.

This page can be opened only a few times. Download the key and save the password now.

Linux / macOS
1. gpg --import <name>.asc
2. gpg --output <file> --decrypt <file>.gpg
   (enter the password from this page)

Windows
1. Install Gpg4win and open Kleopatra.
2. Import the downloaded .asc file.
3. Choose Decrypt/Verify on the .gpg file and enter the password.

Decryption fails? Check that the whole file downloaded and that the password was copied without
spaces. Support: <contact>, quote your order number.
```

## PGP bundle — Polski

Tytuł: `<Nazwa aplikacji> <wersja> — klucz do odszyfrowania`

```
Otrzymujesz klucz, który odblokowuje <Nazwa aplikacji> <wersja>.

Tę stronę można otworzyć tylko kilka razy. Pobierz klucz i zapisz hasło od razu.

Linux / macOS
1. gpg --import <nazwa>.asc
2. gpg --output <plik> --decrypt <plik>.gpg
   (podaj hasło z tej strony)

Windows
1. Zainstaluj Gpg4win i otwórz Kleopatra.
2. Zaimportuj pobrany plik .asc.
3. Wybierz Odszyfruj/Zweryfikuj na pliku .gpg i podaj hasło.

Nie da się odszyfrować? Sprawdź, czy plik pobrał się w całości i czy hasło skopiowano bez spacji.
Pomoc: <kontakt>, podaj numer zamówienia.
```

## Action only (licence from a webhook) — English

Title: `<Product> licence`

```
Press the button to issue your licence. The key appears on this page a few seconds later.
Save it now: the page can be opened only a few times.
Support: <contact>, quote your order number.
```

## Action only — Polski

Tytuł: `Licencja <Produkt>`

```
Naciśnij przycisk, aby wydać licencję. Klucz pojawi się na tej stronie po kilku sekundach.
Zapisz go od razu: stronę można otworzyć tylko kilka razy.
Pomoc: <kontakt>, podaj numer zamówienia.
```
