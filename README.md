# Alphatel M-LINE → Home Assistant

> **Stav:** ve vývoji. Ověřeno na jedné ústředně M-LINE (firmware 0x45) s Home Assistant 2026.9; zápis konfigurace zatím testován jen proti simulátoru.
> **Status:** work in progress, tested on a single Alphatel M-LINE PBX. Documentation is in Czech for now.

**Instalace přes HACS:** HACS → ⋮ → Vlastní repozitáře → `https://github.com/AT622CZ/ha-alphatel-mline`, typ *Integrace*.

Vlastní integrace pro ústřednu Alphatel M-LINE / T-LINE přes RS-232. Protokol
jsem získal disassemblováním programu `TSET.EXE` (Turbo Pascal 6).

## Co umí

| Entita | Význam |
|---|---|
| `binary_sensor` **Linka 21..38 vyvěšeno** | sluchátko je zvednuté |
| `binary_sensor` **Linka 21..38 zvoní** | pobočka zvoní (vnitřní nebo příchozí hovor) |
| `binary_sensor` **Státní linka 91..94 obsazena** | státní linka je obsazená |
| `binary_sensor` **Státní linka 91..94 příchozí** | na státní lince je příchozí hovor |
| `sensor` **Poslední hovor** | poslední záznam z evidence hovorů (číslo, linka, impulsy, délka, čas) |
| `sensor` **Záznamy hovorů v paměti**, **Čas ústředny**, **Verze firmware** | diagnostika |
| `sensor` **Surový stav** (ve výchozím stavu vypnutý) | surové bajty pro kontrolu dekódování |
| `button` **Nastavit čas ústředny** | zapíše do ústředny čas z HA |
| událost `mline_call` | vyvolá se pro každý nový záznam v evidenci hovorů |
| služby `mline.sync_time`, `mline.read_memory` | nastavení hodin / čtení paměti (pro ladění) |

Příklad automatizace:

```yaml
trigger:
  - platform: event
    event_type: mline_call
action:
  - service: notify.mobile_app
    data:
      message: "Linka {{ trigger.event.data.extension }} volala {{ trigger.event.data.number }} ({{ trigger.event.data.duration }} s)"
```

## Hardware

* Sériový port ústředny: **DB-9 samec**, **2400 Bd, 8N1**, bez řízení toku.
* **Pozor: holý modul CH340 má TTL úrovně (0/5 V nebo 3,3 V), ústředna pracuje
  s úrovněmi RS-232 (±12 V).** Potřebujete převodník USB-RS232 s převodníkem
  úrovní (CH340/PL2303/FTDI + MAX232/MAX3232 a konektor DB-9). Přímé připojení
  TTL nebude fungovat a může modul poškodit.
* Ústředna je zapojená jako DTE (stejně jako PC), takže potřebujete kabel
  **nulový modem** (dutinky/dutinky) podle manuálu:

| Ústředna DB-9 | Signál | PC / převodník DB-9 |
|---|---|---|
| 2 | RxD (vstup) | 3 TxD |
| 3 | TxD (výstup) | 2 RxD |
| 6 | DSR (vstup) | 4 DTR |
| 5 | GND | 5 GND |

* Přepínač **PRINT** nemá být v poloze ON (průběžný tisk hovorů jde stejnou
  sériovou linkou a rušil by komunikaci). Přepínač 12 volí sériovou (I) nebo
  paralelní (II) tiskárnu. Záznamy hovorů zůstávají v paměti ústředny i bez
  tisku a integrace je čte odtamtud.

## Síťový převodník Ethernet/RS-232

Místo USB převodníku lze použít síťový převodník v režimu TCP server (např.
Papouch GNOME232, výchozí IP 192.168.1.254, datový port 10001). Jako port zadejte
`socket://IP:port`, např. `socket://192.168.1.254:10001`. Převodníky s RFC 2217
lze zadat jako `rfc2217://IP:port`.

* Rychlost a formát nastavte v převodníku: 2400 Bd, 8N1, bez řízení toku.
* Kabel k zařízení je stejný jako u USB převodníku (převodník má konektor DB-9
  samec zapojený jako PC).
* Změnu portu u existující integrace: ⋮ → **Překonfigurovat**.

## Kontrola komunikace

Integrace hlásí „v pořádku“ jen tehdy, když ústředna opravdu odpovídá.

* **Ověření na požádání:** v integraci ⋮ → **Znovu načíst**. Když ústředna
  neodpoví, integrace zůstane s chybou a HA to samo zkouší znovu. Totéž bez
  načítání udělá tlačítko **Ověřit komunikaci** (při neúspěchu skončí chybou).
* **Ztráta za provozu:** `binary_sensor` **Komunikace** přejde na *Odpojeno*
  a ostatní entity na *Nedostupné*. Trvá-li to minutu, přibude hlášení v
  **Nastavení → Opravy** a chybu ukáže i sama integrace. Po obnovení spojení
  vše zmizí samo.

Upozornění na telefon (dokud je integrace v chybě, je senzor *Nedostupné*, proto
oba stavy; ID entity si upravte podle své instalace):

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.alphatel_m_line_komunikace
    to: ["off", "unavailable"]
    for: "00:02:00"
actions:
  - action: notify.mobile_app_telefon
    data:
      message: "Ústředna nekomunikuje!"
```

## Instalace

1. Zkopírujte `custom_components/mline` do `/config/custom_components/mline` na RPi.
2. Restartujte HA → Nastavení → Zařízení a služby → Přidat integraci → **Alphatel M-LINE**.
3. Vyberte port (ideálně `/dev/serial/by-id/usb-1a86_...`, ten se po odpojení a
   znovupřipojení nemění).
4. V možnostech integrace lze nastavit, které pobočky a státní linky jsou
   zapojené, interval dotazování a denní synchronizaci hodin.

Test bez HA (na RPi nebo PC, stačí `pip install pyserial`):

```bash
python3 mline_cli.py /dev/ttyUSB0 info
```

```bash
python3 mline_cli.py /dev/ttyUSB0 monitor
```

```bash
python3 mline_cli.py /dev/ttyUSB0 calls 10
```

`monitor` při každé změně vypíše surové bajty a dekódovaný stav. Zvedněte
sluchátko, zavolejte mezi pobočkami a zavolejte zvenku, a zkontrolujte, že se
rozsvítí správné linky.

## Protokol (z TSET.EXE)

Každý bajt z PC ústředna vrátí jako echo. Jedinou výjimkou je `R`, na které
ústředna odpoví jedním datovým bajtem.

```
začátek relace  S→S  T→T
adresa          A→A  lo→lo  hi→hi
čtení           R→data            (adresa se sama zvyšuje; TSET čte po 32 bajtech)
zápis           W→W  data→data    ('?' = odmítnuto)
konec           E→E  cmd→cmd      cmd: X = konec, E = použít konfiguraci, D = použít datum/čas; '!' = odmítnuto
```

Při nesouhlasu echa nebo vypršení času TSET opakuje krok od `A` (znovu nastaví adresu).

### Mapa paměti

| Adresa | Délka | Obsah |
|---|---|---|
| 0x0009 | 2 | maska vyzvánění A (bit0 = linka 21 … bit7 = 28, 2. bajt = 31..38) |
| 0x0023 | 4 | stav státních linek 91..94: bit 0x40 = obsazeno, >0x28 bez 0x40 = zvoní |
| 0x002F | 8 | pro každou státní linku 16bitová maska poboček, které vyzvání |
| 0x0037 | 2 | vidlice: bit 1 = zavěšeno, 0 = vyvěšeno |
| 0x003D | 2 | maska vyzvánění B |
| 0x8000 | 8 | hlavička evidence hovorů: [0..1] ukazatel zápisu, [4..5] nejstarší záznam (LE) |
| 0x8008 | 8 | generální zpřístupnění: 2 B na státní linku, obě nenulové = zapnuto |
| 0x8050 | 16 | přesměrování, 1 B na pobočku: `0x80 | (kód-53)<<4 | 8 pro 31..38 | index`, 0 = vypnuto |
| 0x8060 | 16 | zpětné vyzvonění, 1 B na pobočku: 0x80+i → 21+i, 0x88+i → 31+i, 0xC8+i → 91+i |
| 0x8080 | 32 | buzení jednou, 2 B BCD `hh mm` na pobočku, FF = vypnuto |
| 0x80A0 | 32 | buzení denně, stejně |
| 0x80C0 | 8 | zpřístupnění: pro každou státní linku 16bitová maska poboček, které zvoní |
| 0x80E8, 0x80F3 | 6 + 6 | parkoviště 1..6 |
| 0x857A | 1 | blokování přesměrování (FF = ANO) |
| 0x80D0 | 6 | hodiny BCD `hh mm ss DD MM YY` (po zápisu ukončit `E`,`D`) |
| 0x80D8 | 4 | časy přepínání DEN/NOC, BCD |
| 0x81A2…0x81EE | | konfigurace (oprávnění, vyzvánění, globální parametry) |
| 0x81EF | 1 | verze firmwaru |
| 0x8200 | 0x280 | zkrácené volby |
| 0x8580–0xFFFF | | kruhový buffer evidence hovorů, 16 B na záznam |

Záznam hovoru (16 B, BCD / číslice po půlbajtech):
`[0]` pobočka, `[1]` státní linka, `[2..6]` číslo (půlbajt 1–9, A = 0, 0 = pauza,
F = konec), `[7..8]` impulsy, `[9..10]` sekundy, `[11]` hh, `[12]` mm, `[13]` DD,
`[14]` MM, `[15]` YY.

## Služby z telefonů v HA (M-LINE)

Pro každou zapojenou pobočku:

| Entita | Odpovídá volbě z telefonu |
|---|---|
| `select` **Linka X přesměrování** + **Linka X přesměrovat na** | 53 / 54 / 55 / 56 + linka, zrušení 63 |
| `time` **Linka X buzení jednou / denně** | 75 hh mm / 76 hh mm |
| `button` **Linka X zrušit buzení jednou / denně** | 75 33 / 76 33 |
| `switch` **Linka X zvoní ze státní 9Y** | 5 9Y / 6 9Y |
| `sensor` **Linka X zpětné vyzvonění** + tlačítko zrušit | 4 / 64 |

Pro celou ústřednu: generální zpřístupnění (stav + zrušení, 7 9x / 77), blokování
přesměrování (stav), zaparkované hovory + úklid parkoviště (45), hromadná zrušení
(72 6x). Totéž jde z automatizací přes akce `mline.set_redirect`,
`mline.set_alarm`, `mline.set_access` a `mline.cancel`.

Příklad – zazvonit na lince 23 za 1 minutu:

```yaml
action: mline.set_alarm
data:
  line: 23
  time: "{{ (now() + timedelta(minutes=1)).strftime(%H:%M) }}"
```

Zatím chybí: zkrácené volby (78 vv …), univerzální spínače (51 x / 61 x) a
zapnutí generálního zpřístupnění a blokování přesměrování (TSET je umí jen číst
a rušit). Doplní se podle výpisu paměti ze skutečné ústředny.

## Konfigurace ústředny v HA (TSET „Nastavení“)

Čte se při startu a každých 5 minut. Každá změna z HA přepíše jen daný údaj a
relaci ukončí příkazem „použít konfiguraci“ (`E`), stejně jako TSET.

| Oblast | Entity |
|---|---|
| Oprávnění pobočky | smí zpřístupnit / volat přes státní 9x, oprávnění volání (místní … mezistátní), napojení a parkování, privilegované služby, v noci podle linky 00 |
| Vyzvánění | zvoní ve dne / v noci ze státní 9x |
| Státní linka | evidence hovorů (ne / 16 kHz / vždy), generální zpřístupnění povoleno, DTMF, provolba |
| Noční provoz | noční linka 00, noční provoz podle dne v týdnu, začátek denního a nočního provozu |
| Časy | 9 časových konstant (zpoždění volby, přesměrování, doby vyzvánění, zámek, flash) |
| Vypnuté ve výchozím stavu | vrátný 1/2, mód M8, Flash, zákaz upozorňování, přímý přístup, fax linka, módy spínačů |

Mapa paměti konfigurace je v `protocol.py` (`CONFIG_REGIONS`); firemní hodnoty
z TSET se dekódují přesně na tabulky v manuálu (viz test).

Události jsou i jako entity (`event.…`): „Odchozí hovor“ a „Obnova po výpadku
napájení“.

## Obnova po výpadku napájení ústředny

S vybitou záložní baterií ústředna po výpadku zapomene hodiny i služby. Volba
**„Po výpadku napájení ústředny obnovit…“** v nastavení integrace to řeší:

* dokud jdou hodiny ústředny správně, HA si průběžně ukládá přesměrování,
  buzení a zpřístupnění státních linek (i změny udělané z telefonů),
* když hodiny ukazují datum starší než 30 dní, bere se to jako výpadek: HA
  nastaví čas, zapíše uložené služby zpět, vyvolá událost `mline_restored` a
  zobrazí oznámení,
* generální zpřístupnění, zpětná vyzvonění, parkoviště a evidence hovorů se
  neobnovují.

Před prvním použitím jednou nastavte čas ústředny (tlačítko „Nastavit čas
ústředny“), jinak HA nemá platný stav, který by si uložil.

## Známá omezení / co ověřit na ústředně

* Význam stavových bitů pochází z vykreslovacího kódu TSET („Sleduj Služby“).
  Vyvěšení, vyzvánění a státní linky by měly sedět, ale jednou je ověřte
  pomocí `mline_cli.py monitor`.
* Která pobočka hovoří s kterou státní linkou (živé zobrazení „Tarif“) a stavy
  služeb (přesměrování, DEN/NOC) zatím dekódované nejsou. Jsou v paměti a dají
  se doplnit, až bude k dispozici živý výpis.
* TSET během relace čte i verzi firmwaru a s verzemi < 0x42 odmítá pracovat.
  Integrace verzi jen zobrazuje a nevynucuje ji.
