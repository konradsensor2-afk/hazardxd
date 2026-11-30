# Trading212 AutoBot 3.3 (32-bit) – motyw Matrix

![Podgląd](podglad_matrix.png)

![Wybór ETF i portfel](podglad_portfel_etf.png)

![Klucze API](podglad_klucze.png)

Bot do automatycznej gry na giełdzie przez Trading 212. Cały program jest w jednym pliku `AutoBot.pyw` i działa na samym Pythonie, bez dodatkowych bibliotek.

## Co potrafi
- **Automatycznie kupuje i sprzedaje.** Kupuje na skoku wolumenu przy trendzie wzrostowym, sprzedaje przez trailing stop, stop-loss albo po osiągnięciu celu zysku.
- **Dwa tryby gry:**
  - **Ostrożna:** skan co 15 min, do 3 pozycji, cel +6%, stop −3,5%.
  - **Agresywna:** skan co 5 min, do 5 pozycji, niższe progi wejścia, szybsza sprzedaż (cel +4%, stop −2,5%). Częstsze transakcje i większe ryzyko.
- **Skarbiec:** zysk z każdej sprzedaży trafia do skarbca i bot nim nie gra. Gra tylko kwotą do gry pomniejszoną o ewentualne straty. To skarbiec wirtualny: pieniądze zostają na koncie Trading 212, bo API nie pozwala na przelewy, ale bot ich nie rusza.
- **Notowania na żywo:** ceny, zmiana dzienna, wolumen i ocena bota dla każdej spółki lub ETF.
- **Zdarzenia:** w widoku głównym pokazują się tylko komunikaty KUPIŁEM, SPRZEDAŁEM, STRACIŁEM i CZEKAMY. Przy kupnie i sprzedaży w rogu ekranu wyskakuje okienko.
- **ETF z Trading 212:**
  - przycisk **„Wszystkie ETF”** wczytuje pełną listę ETF do bota,
  - przycisk **„Wybierz ETF…”** otwiera okno z wyszukiwarką i filtrem waluty. Klikając wiersze, zaznaczasz wybrane ETF, a potem dodajesz je do listy albo zastępujesz nimi listę bota.
- **Portfel:** zakładka z odczytem wszystkich kupionych akcji i ETF na koncie: ilość, średnia cena, cena teraz, wartość, wynik i informacja, kto kupił (BOT albo Ty). Odświeża się sama, gdy bot gra, albo po kliknięciu „Odczytaj portfel”.
- **Wartość portfela** i wolne środki odczytywane z konta.
- **Klucze API:** pola na klucz i sekret z przyciskami „Wklej” i „Pokaż” (oraz Wklej pod prawym przyciskiem myszy). Okno **„Klucze demo / prawdziwe…”** pozwala zapisać osobny klucz i sekret dla konta demo i dla prawdziwego, a przyciskiem „Sprawdź” przetestować każdy z nich. Przy zmianie konta bot sam bierze właściwy klucz.
- **Giełda testowa:** sztuczny rynek z ustawieniami: trend (od mocnych spadków do mocnych wzrostów), zmienność, częstość skoków wolumenu i prędkość czasu (do 300×). Dzięki temu w kilka minut widać, jak bot się zachowuje.

## Konta
| Tryb | Co się dzieje |
|---|---|
| Giełda testowa | Sztuczny rynek, nic nie jest wysyłane do Trading 212 |
| Demo T212 | Prawdziwe zlecenia na wirtualnym koncie demo (potrzebny klucz z konta demo) |
| Prawdziwe | Prawdziwe pieniądze (potrzebny klucz z konta prawdziwego, start wymaga potwierdzenia) |

## Uruchomienie
- **Z GitHuba:** po wgraniu plików wejdź w **Actions** → ostatnie uruchomienie → **Artifacts** → `AutoBot32-windows` i pobierz `AutoBot32.exe`.
- **Bez GitHuba:** zainstaluj Python 3.11 „Windows installer (32-bit)” i kliknij dwa razy `AutoBot.pyw`. Plik `zbuduj_exe.bat` zrobi z niego `AutoBot32.exe`.

Ustawienia, stan bota i log zapisują się w `%APPDATA%\T212AutoBot`.

## Ważne
- Ceny i wolumen pochodzą z Yahoo Finance, bo API Trading 212 nie udostępnia notowań. Niektóre mniej popularne ETF mogą nie mieć danych i wtedy bot je pomija.
- Na koncie prawdziwym API pozwala tylko na zlecenia rynkowe, więc możliwy jest poślizg ceny.
- To narzędzie, a nie porada inwestycyjna. Tryb agresywny oznacza większe ryzyko strat. Zacznij od giełdy testowej i konta demo.
