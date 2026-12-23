# Decyzje architektoniczne

Plik append-only: nowe decyzje na dół, stare zostają. Każdy wpis ma kontekst,
wybór, alternatywy które rozważaliśmy i krótkie "dlaczego".

Format inspirowany [ADR](https://adr.github.io/) ale lżejszy — to projekt
2-osobowy, nie potrzebujemy ceremonii.

Jak edytować: dodaj nowy nagłówek `## NNN — Tytuł (data)` na końcu. Nigdy nie
zmieniaj starych wpisów — zamiast tego dopisz nową decyzję "supersedes NNN".

---

## 001 — Pure functions zamiast klasycznej warstwy service (2026-06-02)

**Kontekst.** Standard w Spring/Java to `Controller → Service → Repository`.
W FastAPI łatwo zrobić to samo, ale router-y mają już typing + Pydantic +
Depends — większość tego co w Javie robiłby cienki controller.

**Decyzja.** Brak osobnej warstwy `service/`. Logika rozłożona na:
- `domain/` — **czyste funkcje** bez I/O (`scoring.calculate_points`, `predictions.is_prediction_allowed`)
- `routers/` — orkiestracja (woła `domain/` + `db/queries.py`, zwraca HTTP)
- `db/queries.py` — SQL jako stałe + funkcje opakowujące
- `services/` (folder) — **klienci ZEWNĘTRZNYCH** API (football-data, Resend),
  nie logika biznesowa. Uwaga na pułapkę nazewniczą: to nie spring-service.

**Alternatywy.** Klasyczna trójwarstwa Spring-style. Odrzucone bo dodaje
pliki/abstrakcje bez korzyści przy ~10 endpointach. Iron rule z CLAUDE.md
(warstwy się nie krzyżują: domain→nic, db→nic poza domain) daje tę samą
dyscyplinę bez ceremonii.

**Kiedy zrewidować.** Jeśli logika `submit_prediction`-style zaczyna się
powtarzać w >1 routerze albo w background-job-ach, ekstraktować do funkcji
w `services/predictions.py`. Wciąż funkcja, nie klasa.

---

## 002 — `pwdlib[argon2]` zamiast `passlib[bcrypt]` (2026-06-02)

**Kontekst.** CLAUDE.md pierwotnie zakładał `passlib[bcrypt]` (powszechny
wybór sprzed kilku lat). `passlib` jest jednak praktycznie nieutrzymywany
(ostatnie wydanie 2020) i rzuca AttributeError z `bcrypt >= 4.1`.

**Decyzja.** `pwdlib[argon2]` + `PasswordHash.recommended()` (Argon2id z
sensownymi parametrami pamięci/czasu).

**Alternatywy.**
- `bcrypt` bezpośrednio — działa, ale `bcrypt` cost 12 jest gorszy od
  Argon2id na nowoczesnym sprzęcie GPU.
- `passlib[bcrypt]` — stary konsensus, dziś dług techniczny.
- `argon2-cffi` bezpośrednio — pwdlib jest cienkim wrapperem, zapina się
  ładniej z FastAPI tutorial-em.

**Dlaczego.** FastAPI w aktualnej dokumentacji oficjalnie rekomenduje pwdlib
+ Argon2id. Argon2id wygrał Password Hashing Competition 2015, jest odporny
na ASIC/GPU dzięki dużemu zużyciu RAM (~64 MB per hash).

---

## 003 — JWT w `HttpOnly` cookie, nie w localStorage (2026-06-02)

**Kontekst.** Frontend musi gdzieś przechowywać token sesji. Dwa style:
localStorage + ręczne dorzucanie do `Authorization: Bearer`, albo cookie
ustawiane przez backend.

**Decyzja.** JWT w cookie z flagami `HttpOnly + SameSite=Lax + Secure (prod)`.
`Max-Age` = 7 dni (zgodnie z `JWT_EXPIRE_DAYS`). CORS z
`allow_credentials=True`, axios z `withCredentials: true`.

**Alternatywy.**
- localStorage. Odrzucone — XSS daje atakującemu pełen dostęp do tokenu
  (`document.cookie` go nie widzi przy `HttpOnly`).
- Cookie bez `SameSite`. Odrzucone — CSRF na POST z evil.com przeszłoby.
- `SameSite=Strict`. Odrzucone — psuje przypadki "user klika link z emaila"
  (browser nie wyśle cookie). `Lax` to złoty środek.

**Konsekwencje.** Frontend nigdy nie dotyka tokenu ręcznie — przeglądarka
zarządza sama. `/auth/refresh` przedłuża sesję. `/auth/logout` czyści cookie.

---

## 004 — Upsert na `POST /predictions` zamiast osobny PUT (2026-06-02)

**Kontekst.** User może zmienić typ aż do gwizdka. Dwie ścieżki: osobny
`PUT /predictions/{id}` na update + `POST /predictions` na create, albo
jeden endpoint upsert-owy.

**Decyzja.** Jeden `POST /predictions` z `INSERT ... ON CONFLICT (user_id,
match_id) DO UPDATE`. Zawsze 200 OK z aktualnym typem. Frontend nie musi
sprawdzać "czy już typowałem".

**Alternatywy.** Pełen REST (POST + PUT + GET). Odrzucone — więcej routes,
więcej kodu frontu, ten sam efekt biznesowy. UNIQUE constraint w DB zapewnia
"jeden typ per user per match" niezależnie od ścieżki HTTP.

**Konsekwencje.** Brak race condition na "sprawdź czy istnieje, potem
wstaw" — jeden round-trip do DB. Walidacja deadline-u (`kickoff_at > NOW()`)
w routerze przez `domain.predictions.is_prediction_allowed`.

---

## 005 — Admin gating: `ADMIN_EMAILS` w `.env`, nie kolumna `users.is_admin` (2026-06-02)

**Kontekst.** Endpoint `POST /matches/{id}/result` musi być chroniony przed
losowym userem. CLAUDE.md mówi "admin" ale nie precyzuje mechanizmu.
W schemacie nie ma `users.is_admin`.

**Decyzja.** Lista emaili przez przecinek w `.env`:
```env
ADMIN_EMAILS=bartek@example.com,kolega@example.com
```
Dependency `get_admin_user` (w `routers/deps.py`) sprawdza
`current_user.email` przeciw liście → 403 jeśli nie pasuje.

**Alternatywy.**
- `users.is_admin BOOLEAN` (migracja 004) + dependency czyta z DB. Odrzucone
  bo: 2-osobowy zespół, stała lista, admin to backup (główna ścieżka =
  auto-update z football-data.org), więcej kodu na feature który pewnie nie
  będzie potrzebny po MVP.
- Brak auth (dev only). Odrzucone — niebezpieczne, ktoś mógłby wpisać
  fałszywe wyniki.

**Konsekwencje.** Promowanie nowego admina = edycja `.env` + restart
backendu. Tożsamość jest emailem — jeśli kiedyś dodamy zmianę emaila przez
UI, admin status pęknie (acceptable risk, email nie jest zmienialny przez
UI w MVP).

**Kiedy zrewidować.** Jeśli adminów będzie >5 lub często się zmieniają.
Migracja do kolumny `is_admin` zajmie ~30 minut.

---

## 006 — Migracje SQL append-only, bez tabeli śledzącej (2026-06-02)

**Kontekst.** Trzymamy migracje jako `db/migrations/NNN_nazwa.sql`. Trzeba
zdecydować jak je aplikować.

**Decyzja.** Bash script `scripts/migrate.sh` aplikuje wszystkie pliki w
kolejności leksykograficznej przez `psql -v ON_ERROR_STOP=1`. **Brak tabeli
`schema_migrations`** śledzącej co zaaplikowane.

**Alternatywy.**
- Alembic / yoake / manual `schema_migrations` table. Odrzucone na teraz —
  overhead dla 3-osobowego zespołu migracji.
- Re-runnable migrations (`IF NOT EXISTS` wszędzie). Odrzucone — utrudnia
  pisanie i ukrywa pomyłki.

**Konsekwencje.** Ponowne uruchomienie skryptu na zapełnionej bazie sypnie
się fail-fast (UNIQUE/relation exists). To zamierzona ochrona przed
podwójną aplikacją. Flaga `--reset` daje czysty start w dev.

**Kiedy zrewidować.** Przed pierwszym deploy-em na Supabase / przy >10
migracjach. Wtedy doda się `schema_migrations` + lekki migrator.

---

## 007 — Login rate limiting in-memory, nie Redis (2026-06-04)

**Kontekst.** CLAUDE.md wymaga rate limitingu na `/auth/login`: 5 prób/min
per IP, blokada 15 min. Trzeba gdzieś trzymać stan licznika prób per IP.

**Decyzja.** Stan **in-memory** — zwykły `dict[str, RateLimitState]` w
`routers/auth.py`. Czysta logika (`is_locked`, `record_failure`) w
`domain/rate_limit.py` dostaje `now` jako argument → testowalna bez zegara.
Liczymy tylko **nieudane** próby; udane logowanie czyści licznik dla IP.
IP czytane z `X-Forwarded-For` (za proxy Railway), fallback `client.host`.

**Alternatywy.**
- Redis — poprawne dla multi-instance, ale dodatkowa infra + zależność dla
  feature który na single-instance działa trywialnie. Odrzucone na teraz.
- Postgres (tabela z próbami) — przesada, dokłada zapis do DB na każdy login.
- Biblioteka `slowapi` — działa, ale to kolejna zależność; nasza logika to
  ~30 linii i jest w pełni pod kontrolą + przetestowana.

**Konsekwencje.** Stan **nie przeżywa restartu** procesu (restart = reset
liczników) i **nie jest współdzielony** między workerami/instancjami. Dla
MVP na jednym kontenerze Railway to akceptowalne — restart i tak rozłącza
sesje, a brute-force i tak musiałby zmieścić się w oknie między restartami.

**Kiedy zrewidować.** Gdy uruchomimy >1 worker uvicorna (`--workers N`) lub
>1 instancję na Railway — wtedy każdy proces ma własny licznik i limit się
rozjeżdża. Przejście na Redis (np. `redis-py` + ten sam `domain/rate_limit`).

---

## 008 — Docker: nginx serwuje front + reverse-proxy /api do backendu (2026-06-04)

**Kontekst.** Chcieliśmy `docker compose up` odpalające całość (db + backend
+ frontend). Frontend (React Router) ma trasy `/matches`, `/ranking`,
`/leagues`, `/predictions` — IDENTYCZNE z endpointami API. Gdyby nginx
proxy-ował te ścieżki do backendu, strony Reacta zwracałyby JSON zamiast HTML.

**Decyzja.** Frontend budowany na produkcję (`npm run build`) i serwowany
przez nginx (`mundial-frontend/Dockerfile`, multi-stage node→nginx).
API pod prefiksem **`/api`**: nginx `location /api/ { proxy_pass
http://backend:8000/; }` — trailing slash zdejmuje `/api`, backend nie wie
o prefiksie i nie wymaga zmian. Reszta ścieżek → SPA fallback
(`try_files ... /index.html`). Wszystko na jednym originie `:8080` →
cookie `SameSite=lax` działa bez CORS. `root` `docker-compose.yml` spina
db+backend+web; `mundial-backend/docker-compose.yml` (samo db) zostaje na
dev z lokalnym hot-reload.

**Alternatywy.**
- Proxy konkretnych ścieżek (`/auth`, `/matches`...) bez prefiksu —
  odrzucone, bo `/matches` itd. kolidują z trasami Reacta.
- Frontend i backend na osobnych originach + CORS — działa, ale komplikuje
  cookie (SameSite, credentials) i odbiega od prod single-origin.
- Vite dev server w kontenerze (hot-reload) — zostaje jako opcja dev przez
  lokalne `npm run dev`, nie w prod compose.

**Konsekwencje.**
- Frontend woła `/api/*`. W kodzie zero zmian — `axios.js` czyta
  `VITE_API_URL`, ustawiany na `/api` w build (ARG w Dockerfile). Lokalny
  `npm run dev` ma `VITE_API_URL` puste → vite proxy łapie `/auth` itd.
- Nginx przekazuje `X-Forwarded-For` — bez tego rate limiter (#007) widziałby
  wszystkich jako IP nginx i blokował cały serwis po 5 nieudanych logowaniach.
- Backend entrypoint czeka na postgres (`pg_isready`) i migruje tylko gdy
  schema pusta (`to_regclass('public.users')`). Spójne z #006 — brak
  przyrostowych migracji na zainicjalizowanej bazie.

---

## 009 — Bonusy globalne per user, nie per liga (2026-06-04) — supersedes #005

**Kontekst.** Pierwotnie `bonus_predictions` i `group_advance_predictions`
były per `(user, private_league)` — typowałeś mistrza osobno w każdej lidze.
Ale typy MECZÓW (`predictions`) są globalne: `UNIQUE (user_id, match_id)`,
bez ligi — typujesz raz, liczy się we wszystkich ligach. Dwa różne modele
w jednej apce. Dodatkowo globalny `GET /ranking` sumował `bonus_predictions`
po `user_id`, więc bonus usera należącego do N lig liczył się N razy.

**Decyzja.** Bonusy też globalne per user, spójnie z meczami. Migracja 005
usuwa `private_league_id` z obu tabel. Nowe UNIQUE: `bonus_predictions
(user_id)`, `group_advance_predictions (user_id, group_name, team_id)`.
Endpointy bez `league_id`: `POST/GET /bonus/champion`,
`POST/GET /bonus/group-advances` (wcześniej `/bonus/champion/{league_id}`).
Liga to tylko filtr rankingu — `GET /ranking/{league_id}` pokazuje globalne
typy członków danej ligi.

**Dlaczego.** (1) Spójność — jeden model dla wszystkich typów. (2) UX —
typujesz mistrza raz, nie raz na ligę; tak działają typery dla znajomych
(kicktipp). (3) Naprawia double-counting bonusów w globalnym rankingu.
(4) Frontend Daniela już to zakładał (`champion_team_id` bez `league_id`).

**Alternatywa.** Front dosyła `league_id` (mniejsza zmiana) — odrzucone,
utrwala niespójność z meczami i zły UX (typuj mistrza w każdej lidze osobno).

**Konsekwencje.** Migracja zakłada czyste dane — user z bonusami w wielu
ligach złamałby nowy `UNIQUE (user_id)`. W dev: `./scripts/migrate.sh --reset`.

---

## 010 — Wiele rozgrywek, darmowe football-data.org jako jedyne źródło (2026-10-04)

**Kontekst.** Po Mundialu aplikacja (teraz czutka) ma obsługiwać wiele rozgrywek
naraz: Liga Mistrzów, Ekstraklasa, Liga Narodów, top 5 lig. Potrzebne jest
źródło terminarza i wyników. Warunek właściciela: zero kosztów.

**Decyzja.** football-data.org, plan darmowy. Pokrywa Ligę Mistrzów i top 5.
Ekstraklasa i Liga Narodów są w bazie jako nieaktywne rozgrywki bez dostawcy.
Komunikacja z API idzie przez wspólny interfejs `FootballProvider`
(`services/providers/`), więc drugi dostawca to nowy adapter, nie przeróbka.

**Alternatywy.** API-Football (pełne pokrycie, ale darmowy plan bez bieżącego
sezonu, Pro ~19 USD/mies.), TheSportsDB (Ekstraklasa jest, darmowy klucz
obcięty do kilku meczów, ~9 USD/mies.), nieoficjalne API ESPN (bez gwarancji,
Ekstraklasa zwraca 400). Szczegóły w `docs/data-source.md`.

**Konsekwencje.** 6 z 8 docelowych rozgrywek. Wyniki z opóźnieniem (plan
darmowy), limit 10 zapytań/min — synchronizacja musi grupować zapytania.

---

## 011 — Hierarchia rozgrywka → sezon → runda → mecz, profile punktacji (2026-10-04)

**Kontekst.** Schemat był zaszyty pod Mundial: `matches.stage` z listą faz
turnieju, `scoring_rules` z jednym wierszem na fazę, drużyna w jednej lidze,
grupa w kolumnie drużyny.

**Decyzja.** Tabele `competitions`, `seasons`, `rounds`, `season_teams`;
punkty w `scoring_profiles` + `scoring_profile_rules` (wiersz `default` jako
zapas), profil przypisany do sezonu. Punktujemy wynik po 90 minutach; dogrywka
i karne w osobnych kolumnach. Migracja 005 w stylu expand → contract: dodaje
nowe struktury, przepisuje Mundial jako archiwalny sezon, stare kolumny zostają
do osobnej migracji usuwającej. Szczegóły w `docs/data-model.md`.

**Alternatywy.** Kolumny `competition`/`matchday` wprost w `matches` bez
tabeli rund — prostsze, ale nazwy i kolejność faz trzeba by trzymać w kodzie
frontu dla każdej rozgrywki osobno (dokładnie ten problem miał Mundial).
Jeden globalny zestaw punktów — odrzucone, bo puchary mają rosnącą punktację
w fazie pucharowej, a archiwum Mundialu musi zachować swoje wartości.

---

## 012 — Jeden runner migracji w Pythonie (2026-10-04) — supersedes #006

**Kontekst.** Wpis #006 opisywał `migrate.sh` bez rejestru, ale `main.py`
miał już własny runner z tabelą `schema_migrations`, który dzielił SQL po
średnikach (psuło się na blokach `DO $$ ... $$`). Dwa mechanizmy, różne
zachowanie.

**Decyzja.** Jedyny runner to `db/migrate.py` z rejestrem `schema_migrations`
(nazwy plików bez zmian, produkcja ma już wpisy 001–004). Plik idzie jako jedno
polecenie w jednej transakcji, z blokadą doradczą. Pliki cofające w
`db/migrations/rollback/`, uruchamiane tylko przez `--down`. `migrate.sh` to
nakładka. Opis w `docs/migrations.md`.

---

## 013 — `db/queries.py` podzielony na pakiet (2026-10-04)

**Kontekst.** `db/queries.py` miał 1400 linii; przy kilku osobach (i agentach)
pracujących równolegle każdy edytował ten sam plik.

**Decyzja.** Pakiet `db/queries/` z modułami per obszar (`users`, `matches`,
`predictions`, `results`, `ranking`, `leagues`, `bonus`, `admin`).
`db/queries/__init__.py` re-eksportuje wszystkie dotychczasowe nazwy, więc
`from db.queries import X` działa bez zmian. Zasada „SQL tylko jako stałe w
warstwie db, parametryzowany przez %s” bez zmian.

---

## 014 — Uproszczenie: bez obserwowania, tylko tryb kupon (2026-11-10, bartek + Claude)

**Kontekst.** Analiza ([ANALIZA_CZUTKA.md](ANALIZA_CZUTKA.md) rozdz. 2.1 pkt 6 i 7.1)
pokazała, że gracz ma za dużo pojęć naraz: „Obserwuj rozgrywki” obok zakresu
ligi, dwa tryby rankingu (`scope` i `coupon`) i joker, który działa tylko w
jednym z nich. Migracja 012 i tak przepisywała zakres ligi do obserwowanych,
więc obserwowanie było w praktyce kopią zakresu ligi.

**Decyzja.**
- **Bez obserwowania.** Rozgrywki gracza to suma zakresów jego lig (liga bez
  zakresu = wszystkie aktywne), a gracz bez ligi ma wszystkie aktywne
  rozgrywki (pula kuponu ogólnego). Liczone w zapytaniu, nic nie jest
  zapisywane. `GET /feed`, `GET /me/upcoming-matches` i flaga
  `in_my_leagues` (dawne `is_followed`, zostaje jako alias) w
  `GET /competitions` korzystają z tej reguły. `POST`/`DELETE
  /competitions/{id}/follow` zostają jako przestarzałe no-opy (204), bo stare
  klienty i service workery mogą je jeszcze wołać. Tabela `user_competitions`
  zostaje w bazie, ale nie jest czytana ani zapisywana.
- **Tylko tryb kupon.** Każda liga liczy ranking z meczów swoich kuponów i ma
  jokera. `POST /leagues` zawsze zakłada ligę `coupon` (pole `ranking_mode` w
  body jest ignorowane), `PATCH /leagues/{id}/settings` z `scope` → 422.
  Migracja 016 przestawiła istniejące ligi na `coupon`, a ich poprzednią
  wartość zapisała w `league_ranking_mode_backup`, więc rollback ją przywraca.
  Sezony archiwalne (Mundial) nie mają kuponów i dalej liczą wszystkie mecze
  (`domain.leagues.effective_ranking_mode`).

**Konsekwencje.** Ligi, które były w trybie `scope`, od teraz liczą w aktywnych
sezonach tylko mecze z kuponów (mecze spoza kuponu znikają z ich sumy). Ligi z
`coupon_auto = true` miały kupony od początku, ale liga z wyłączonym automatem
i bez ręcznych kuponów pokaże tylko bonusy. Kolumna `ranking_mode`, tabela
kopii i `user_competitions` czekają na migrację contract, podobnie jak
endpointy follow. Front usuwa przyciski „Obserwuj”, krok wyboru rozgrywek w
`/witaj` i wybór trybu rankingu.

**Alternatywy.** Ukrycie trybu `scope` tylko we froncie (bez migracji) —
odrzucone, bo stare ligi dalej działałyby bez jokera i z innymi zasadami niż
nowe. Usunięcie `user_competitions` i endpointów follow od razu — odrzucone,
bo zepsułoby stare klienty i rollback; to zrobi osobna migracja contract.

---

## 015 — E-mail bez względu na wielkość liter (2026-12-23) — doprecyzowuje #005

**Kontekst.** Adres e-mail ma działać tak samo, niezależnie od tego, jakimi
literami ktoś go wpisze, a jeden adres ma wskazywać jedno konto.

**Decyzja.**
- Ten sam adres = równe po `lower()` w Pythonie (`domain/emails.py`). SQL-owe
  `lower()` tylko zawęża wyszukiwanie.
- Rejestracja na adres, który ma już konto, dostaje 409 jak przy zajętym adresie.
  Rejestracje ustawiają się w kolejce na blokadzie doradczej w transakcji.
- Logowanie, reset hasła i ponowne wysłanie weryfikacji: wygrywa dokładna
  pisownia, a bez niej jedyne konto z tym adresem. Gdy kont jest kilka i żadne
  nie pasuje dokładnie, nie zgadujemy.
- Admin (`ADMIN_EMAILS`, dowolna wielkość liter): adres z listy wskazuje jedno
  konto, najstarsze z tym adresem.
- Konta admina nie da się usunąć (409, z ustawień i z panelu), dopóki inne konto
  ma ten sam adres.
- Zapisane dane zostają bez zmian, bez migracji.

**Alternatywy.** Unikalny indeks na `lower(email)` albo `citext` — docelowo
lepsze, ale wymaga migracji. Zapisywanie adresów małymi literami — wymaga zmiany
istniejących danych.

**Kiedy zrewidować.** Przy najbliższej migracji tabeli `users`: unikalny indeks
na `lower(email)`, po sprawdzeniu danych.

---

## 016 — Długość sesji, limity prób i granice odpowiedzi API (2026-12-23) — doprecyzowuje #003 i #007

**Kontekst.** Porządki: sesja ma mieć koniec, a limity, cache obrazków i
odpowiedzi API jasne granice. Bez migracji, bez nowych zależności i bez
ustawień, które trzeba zmienić na produkcji.

**Decyzja.**
- Sesja: cookie niesie czas zalogowania (`auth_time`), odnawianie go przenosi.
  Po 180 dniach od zalogowania (`SESSION_MAX_AGE_DAYS`, opcjonalnie) trzeba
  zalogować się ponownie. Cookie wydane wcześniej, bez tego pola, zostaje ważne
  i dostaje czas przy pierwszym odnowieniu. Zmiana hasła liczy się jako nowe
  logowanie (hasło jest wtedy wpisywane).
- Ponowne wysłanie weryfikacji: limit na adres IP i na adres e-mail, jak przy
  resecie hasła.
- Dołączanie do ligi: 10 kodów bez ligi w 15 minut na zalogowanego gracza daje
  15 minut przerwy. Udane dołączenie i ponowne otwarcie zaproszenia do własnej
  ligi się nie liczą. Jak w #007, stan jest w pamięci procesu.
- Proxy obrazków: adres to sam plik o zwykłej ścieżce (bez `?`, `#` i innych
  zapisów tej samej nazwy), cache na dysku do 50 MB i 2000 obrazków.
- Odpowiedzi API: nagłówki `nosniff`, `X-Frame-Options: DENY` i
  `Referrer-Policy` jak na froncie; błędy 422 bez przesłanych wartości; hasło
  przy logowaniu do 128 znaków.

**Alternatywy.** Sesje zapisane w bazie (można unieważniać pojedyncze) —
wymagają migracji. Limit dołączania po adresie IP — za dwoma proxy jeden adres
może oznaczać wielu graczy.
