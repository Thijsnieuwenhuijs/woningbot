# Woningbot

Checkt elk uur van 9 tot en met 19 uur huursites in Amsterdam en stuurt nieuwe passende woningen naar jullie Telegram-groep. Is er niets nieuws, dan komt er geen bericht. Na de laatste ronde volgt één dagoverzicht. Draait gratis op GitHub.

## Instellen

1. **Bot aanmaken.** Stuur in Telegram `/newbot` naar [@BotFather](https://t.me/BotFather) en volg de stappen. Je krijgt een token. Deel dat met niemand.
2. **Groep maken.** Maak een groep met je huisgenoot, voeg je bot toe en stuur `/start` in de groep.
3. **Token opslaan.** Ga in deze repo naar *Settings > Secrets and variables > Actions > New repository secret*. Naam: `TELEGRAM_TOKEN`, waarde: het token.
4. **Chat-ID ophalen.** Ga naar *Actions > Woningbot > Run workflow* en kies `chat-id`. De bot stuurt het chat-ID in de groep. Sla dat (inclusief minteken) op als secret `TELEGRAM_CHAT_ID`.
5. **Testen.** Start de workflow nog eens met `controle`. Onder *Summary* zie je welke bronnen werken.

Daarna loopt alles vanzelf. De eerste ronde stuurt één overzicht van het bestaande aanbod, daarna komt elke nieuwe woning apart binnen.

## Aanpassen

- **Filters** (huur, m², slaapkamers, plaatsen): `config.toml`
- **Sites** toevoegen of uitzetten: `bronnen.toml`

## Grote platforms

Pararius, Huurwoningen.nl en Hausing weigeren automatisch bezoek. Funda en Kamernet bezoekt de bot ook niet. Je kunt hun alertmails wel laten doorsturen:

1. Maak een **apart** Gmail-adres voor deze alerts, met tweestapsverificatie en een [app-wachtwoord](https://myaccount.google.com/apppasswords). Gebruik niet je gewone adres: een app-wachtwoord geeft toegang tot de hele mailbox.
2. Zet op die sites zoekopdrachten met e-mailalerts aan op dat adres.
3. Sla het adres en het app-wachtwoord op als secrets `MAIL_GEBRUIKER` en `MAIL_WACHTWOORD`.

De bot leest alleen en verandert niets in de mailbox. Dit onderdeel is nog niet met echte alertmails getest.

## Zelf een ronde starten

- **Telefoon of browser:** [Actions > Woningbot](https://github.com/Thijsnieuwenhuijs/woningbot/actions/workflows/woningbot.yml) > *Run workflow*.
- **Terminal op de Mac:** eenmalig `brew install gh` en `gh auth login`, daarna:

  ```
  gh workflow run woningbot.yml -R Thijsnieuwenhuijs/woningbot
  ```

Kies bij *Run workflow* de optie `alles` om het hele huidige aanbod opnieuw te krijgen, ook wat al gemeld is.

## Catalogus

[`data/catalogus.csv`](data/catalogus.csv) bevat elke woning die al in de groep is gezet. Staat een woning erin, dan stuurt de bot hem niet nog een keer, ook niet als een andere site hem plaatst.

## Goed om te weten

- GitHub start geplande taken soms later dan gepland, vooral op drukke momenten.
- De repo moet openbaar zijn: met een besloten repo zijn de gratis minuten te snel op. Iedereen kan dan de filters en de gemelde woningen zien, maar niet de secrets.
- De bot filtert op prijs en minimaal 2 slaapkamers, en slaat Amsterdam-Noord over (postcode 1020 t/m 1039). Aanpassen kan in `config.toml`.
- De bot volgt `robots.txt`, maakt zich bekend als bot en stopt 24 uur met een site die hem weigert.
- Ontbreken m² of slaapkamers, dan krijg je de woning toch, met een vraagteken erbij.
- **Klaar met zoeken?** *Actions > Woningbot > ... > Disable workflow*.

Tests draaien: `pip install -r requirements.txt pytest && pytest`
