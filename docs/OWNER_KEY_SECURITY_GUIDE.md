# Klíč vlastníka (Ed25519): bezpečné vytvoření, uložení, záloha, rotace a obnova

> Průvodce pro vlastníka platformy AI Quant OS. Je česky na výslovné přání vlastníka (2026-12-13).
> Technický popis je v `src/aiq/security/owner_auth.py` a v `docs/SECURITY.md`.

## 1. K čemu klíč slouží

Platforma provede **akce vyhrazené vlastníkovi** jen s podepsaným jednorázovým oprávněním (tokenem). Jde o tyto akce:

| Akce (`--auth-action`) | Co povoluje |
|---|---|
| `autonomy.authorize` | autorizaci režimu Full Autonomy pro jeden konkrétní mandát (§26) |
| `live.authorize` | živé nasazení jedné přesné verze strategie (fáze 7) |
| `lifecycle.owner_transition` | přechody životního cyklu vyhrazené vlastníkovi (LIVE_CANDIDATE, LIVE_APPROVED, ACTIVE) a návrat pozastavené strategie do paper tradingu |
| `kill_switch.release` | uvolnění kill switche paper tradingu |
| `kill_switch.cancel_all_protective` | výjimečné zrušení všech příkazů včetně ochranných stopů |
| `ml.activate_production` | aktivaci ML modelu pro produkční použití |
| `keys.rotate` | výměnu nebo přidání veřejných klíčů vlastníka |

Bez platného podpisu se žádná z těchto akcí neprovede. Přepínač v CLI ani hodnota `Actor.OWNER` v kódu identitu
nedokazují.

**Soukromý klíč nikdy neopouští váš počítač.**
- Server, repozitář, databáze, výzkumní agenti, LLM ani sandbox pro generovaný kód ho nikdy nevidí.
- Server zná jen **veřejný** klíč (`config/owner_keys.yaml`).
- Claude ani nikdo jiný vás o soukromý klíč nebo jeho heslo nikdy nebude žádat. Kdyby o to někdo žádal, jde o útok.

## 2. Aktuální stav (2026-12-13)

- Je zaregistrovaný klíč `owner-1` s otiskem (fingerprint) `ab165d75991d9554`.
- Vytvořili jste ho na svém notebooku s Windows. Soukromý klíč je v `%USERPROFILE%\.aiq\owner_ed25519.pem`, s právy jen pro vašeho uživatele.
- Klíč zatím **není chráněný heslem**. Doporučujeme ho zašifrovat podle kroku 4.2.
- Plný režim autonomie zůstává vypnutý a živý kapitál je 0. Registrace klíče sama nic nepovoluje.

## 3. Hrozby, proti kterým se chráníme

| Hrozba | Ochrana |
|---|---|
| Krádež souboru s klíčem | šifrování heslem (`--encrypt` / `protect`), práva 0600 nebo ACL jen pro vlastníka, žádné kopie v cloudu |
| Útočník podvrhne vlastní veřejný klíč do `owner_keys.yaml` | **připnutí sady klíčů** v databázi: změnu přijme jen podpis dosavadním klíčem (`keys.rotate`); jinak se všechny akce vlastníka zablokují |
| Opakované použití zachyceného tokenu | jednorázový nonce v append-only tabulce, platnost nejvýše 7 dní (doporučujeme 1 hodinu) |
| Použití tokenu na jinou akci nebo rozsah | podpis pokrývá přesnou akci a rozsah (verze strategie, hash mandátu…) |
| Prozrazení klíče | okamžité odvolání (`revoked: true`), obnova se zpožděním 72 h |
| Ztráta klíče | druhý (záložní) klíč, offline záloha, nouzová obnova se zpožděním 72 h |

## 4. Postupy na vašem počítači

Všechny příkazy spouštějte **na svém počítači**, ne na serveru. Předpoklad je klon repozitáře a `uv sync --frozen`.

### 4.1 Vytvoření nového klíče (s heslem)

```powershell
uv run aiq owner keygen --encrypt --key "$env:USERPROFILE\.aiq\owner_ed25519.pem" --key-id owner-1
```

- Heslo zadáváte interaktivně. Musí mít aspoň 12 znaků; doporučujeme 5 a více náhodných slov.
- Heslo nikdy nezadávejte do příkazové řádky, proměnné prostředí ani chatu.
- Příkaz odmítne zapsat klíč do repozitáře nebo do datového adresáře a nikdy nepřepíše existující klíč.
- Vypíše **veřejný** klíč a jeho otisk. Jen tyto dvě hodnoty smíte poslat dál (např. do PR nebo vlákna).

### 4.2 Zašifrování stávajícího klíče heslem (doporučeno pro `owner-1`)

```powershell
uv run aiq owner protect --key "$env:USERPROFILE\.aiq\owner_ed25519.pem" --out "$env:USERPROFILE\.aiq\owner_ed25519.enc.pem"
uv run aiq owner fingerprint --key "$env:USERPROFILE\.aiq\owner_ed25519.enc.pem"
```

1. Ověřte, že otisk je stále `ab165d75991d9554`. Klíč se nemění, mění se jen jeho ochrana.
2. Starý nešifrovaný soubor bezpečně smažte. Na Windows použijte `sdelete` od Sysinternals nebo aspoň smazání a vysypání koše. Na SSD smazání nezaručuje fyzické přepsání, proto je důležité šifrování celého disku (BitLocker).
3. Od teď používejte `--key ...\owner_ed25519.enc.pem`.

### 4.3 Práva k souboru

- **Windows:**
  ```powershell
  icacls "$env:USERPROFILE\.aiq" /inheritance:r /grant:r "$env:USERNAME:(OI)(CI)F"
  ```
  Zapněte také BitLocker.
- **Linux/macOS:** soubor vzniká s právy `0600`. Adresář nastavte příkazem `chmod 700 ~/.aiq`.
- Adresář `.aiq` **nesynchronizujte** do OneDrive, Dropboxu ani Google Drive.

### 4.4 Podepsání oprávnění

```powershell
uv run aiq owner sign --key "$env:USERPROFILE\.aiq\owner_ed25519.enc.pem" --key-id owner-1 `
    --auth-action kill_switch.release --scope '{"scope": "paper:main"}' --ttl-hours 1 > token.json
```

- Přesný `--scope` vám vždy vypíše serverový příkaz, který token vyžaduje. Například `aiq autonomy authorize` bez tokenu vypíše požadovaný rozsah.
- Token je jednorázový a krátce platný. Na server ho přeneste přes SSH (`scp token.json ...`) a po použití ho smažte.
- Token není tajný klíč. I tak ho nezveřejňujte, dokud nebyl použit.

## 5. Záloha

1. Vytvořte **druhý klíč** `owner-2` (krok 4.1, jiný soubor, jiné heslo) a uložte ho offline. Vhodný je šifrovaný USB disk v trezoru nebo VeraCrypt kontejner.
2. Zaregistrujte ho jako druhý klíč rotací (krok 6.1). Když pak jeden klíč ztratíte, druhým podepíšete výměnu a nemusíte čekat 72 h na obnovu.
3. Hesla uchovávejte odděleně od klíčů, například ve správci hesel (Bitwarden, 1Password, KeePassXC) nebo zalepená na papíře v trezoru.
4. Zálohu jednou za čtvrt roku ověřte příkazem `aiq owner fingerprint --key <záloha>`. Otisk se musí shodovat s registrovaným.

Zálohu nikdy neukládejte na server platformy, do repozitáře, do e-mailu ani do chatu.

## 6. Rotace a odvolání

### 6.1 Plánovaná rotace (přidání nebo výměna klíče)

1. Na svém počítači vytvořte nový klíč (krok 4.1) a jeho veřejný klíč přidejte do `config/owner_keys.yaml` (PR → vaše schválení → nasazení).
2. Platforma novou sadu klíčů **nepřijme**, dokud ji nepodepíšete dosavadním (připnutým) klíčem. Do té doby jsou akce vlastníka zablokované.
3. Na serveru zjistěte hash nové sady:
   ```
   docker compose exec orchestrator aiq owner rotate
   ```
4. Na svém počítači podepište rotaci **starým** klíčem:
   ```
   aiq owner sign --key <starý klíč> --key-id owner-1 --auth-action keys.rotate --scope '{"new_keyset_hash": "<hash>"}' > rotate.json
   ```
5. Na serveru rotaci potvrďte:
   ```
   aiq owner rotate --token-file rotate.json
   ```
6. Stav ověříte příkazem `aiq owner keyset`.

### 6.2 Okamžité odvolání prozrazeného klíče

- U klíče v `config/owner_keys.yaml` nastavte `revoked: true` nebo ho odstraňte.
- Odvolání jen **snižuje** oprávnění, proto platí okamžitě a nevyžaduje podpis. Platforma ho zapíše jako `REVOCATION`.
- Opětovné povolení odvolaného klíče je zvýšení oprávnění, a proto vyžaduje podepsanou rotaci.
- Po odvolání zkontrolujte audit: tabulku `owner_authorization_nonces` (které tokeny byly použity) a záznamy autonomie a kill switche.

## 7. Obnova po ztrátě všech klíčů

Použijte jen tehdy, když nemáte žádný připnutý klíč, ani záložní.

1. Vytvořte nový klíč (krok 4.1) a zapište jeho veřejný klíč do `config/owner_keys.yaml` na serveru.
2. Na serveru (vyžaduje přístup přes SSH) spusťte:
   ```
   aiq owner recover --confirm-recovery
   ```
3. Nová sada klíčů začne platit až **po 72 hodinách**. Celou tu dobu jsou všechny akce vlastníka zablokované.
   - Pokus o převzetí cizí osobou je tak viditelný a lze ho zastavit: obnovte původní `owner_keys.yaml` a podepište rotaci platným klíčem.
   - Zpoždění nelze zkrátit.
4. Ověřte stav příkazem `aiq owner keyset` (`pending_recovery_until`).

## 8. Co platforma garantuje a co ne

**Garantuje (ověřeno testy v `tests/security/test_owner_key_security.py` a `tests/unit/test_autonomy_mode.py`):**
- odmítnutí nepodepsaných, cizích, prošlých, opakovaných tokenů a tokenů s jiným rozsahem;
- jediné úspěšné použití tokenu při souběžných pokusech;
- zablokování po tiché výměně klíče;
- okamžité odvolání;
- 72hodinovou obnovu;
- šifrování klíče heslem;
- to, že runtime kód nikde nepracuje se soukromým klíčem.

**Negarantuje:**
- Ochranu, pokud útočník ovládne současně váš počítač i heslo. Proto používejte BitLocker, aktualizace a druhý offline klíč.
- Ochranu, pokud útočník získá plný root přístup k serveru i databázi. Ten může obejít jakoukoli aplikační kontrolu, proto je server zabezpečený podle `docs/DEPLOYMENT_GUIDE.md`.
- Že podpis vlastníka udělá rozhodnutí bezpečným. Podpis jen dokazuje, že rozhodnutí je vaše. Ochranné stopy a rizikové limity zůstávají v platnosti, ale **nezaručují maximální ztrátu**.
