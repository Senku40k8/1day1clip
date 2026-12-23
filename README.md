# 1 day 1 clip

Publie automatiquement **un clip Valorant par jour** sur TikTok à partir de ta bibliothèque Medal.tv, dans l'ordre chronologique (du plus ancien au plus récent), **sans jamais tourner pendant que tu joues**.

```
Planificateur Windows (toutes les heures ; publication de 13h00 à 23h00, heure de Paris)
        │
        ▼
 règles du jour ──► déjà publié / hors fenêtre / délai 8 h ? ──► sortie immédiate
        │
        ▼
 Valorant ouvert ? ──► oui : « Valorant détecté en cours d'exécution - report d'1 heure »
        │ non
        ▼
 bibliothèque Medal (disque + Medal.tv) ─► file chronologique sans doublons
        │
        ▼
 téléchargement si besoin ─► montage 9:16 (FFmpeg) ─► TikTok Studio (Playwright) ─► state.json
```

## Fonctionnalités

- **Anti-lag** : si `VALORANT.exe` / `VALORANT-Win64-Shipping.exe` tourne (ou le client Riot en train de lancer Valorant) au moment du lancement, le script s'arrête avant tout téléchargement, encodage ou navigateur, et réessaie l'heure suivante. Un traitement déjà commencé va jusqu'au bout **en arrière-plan** même si tu lances une partie : tout tourne en priorité basse (FFmpeg en priorité « inactive »). Pour l'interrompre dans ce cas, mets `"stop_if_game_starts": true`.
- **Fenêtre horaire en heure de Paris** : premier essai à 13h00, nouvel essai toutes les heures jusqu'à 23h00, aucun post entre 23h00 et 13h00. Le fuseau du PC n'a pas d'importance (`timezone` dans `config.json`).
- **Anti-spam** : 1 clip par jour. Un jour manqué est rattrapé dans la fenêtre suivante, avec **au moins 8 h entre deux posts** ; sinon la suite part au lendemain. Jamais plus de 2 posts par jour.
- **Sources Medal hybrides** :
  - les clips présents sur le disque (bibliothèque de l'app Medal + scan du dossier de clips) ;
  - les clips publiés sur Medal.tv mais supprimés du disque, téléchargés en 1080p le temps de la publication.
- **Déduplication** par ID Medal, ID local et nom de fichier. Un original et ses montages (`-trim-`) comptent pour un seul moment : le montage est publié, à la date de l'original.
- **Clips trop courts enchaînés** : un clip de moins de 10 s est mis bout à bout avec les clips suivants (ordre chronologique) jusqu'à dépasser 10 s, dans une seule vidéo. Chaque clip utilisé est marqué comme publié : **aucun clip n'est jamais réutilisé**.
- **Montage 9:16 plein écran** 1080x1920 pour téléphone : le clip est agrandi et recadré au centre (viseur au milieu), H.264/AAC, 60 fps si la source est en 60 fps. Avec `"video_layout": "blur"`, le clip reste entier au centre sur un fond flouté.
- **Publication TikTok** via le navigateur (Edge par défaut) avec une session gardée en local, légende `1 day 1 clip #N` : les hashtags (`#valorant ...`) sont placés quelques lignes plus bas, derrière des lignes invisibles (caractère U+2800), et n'apparaissent qu'en ouvrant la description. Le script attend la fin de la vérification automatique de TikTok (~30 s, 90 s max) puis publie, et confirme la publication dans TikTok Studio. Avant de publier, il vérifie que « 1 day 1 clip #N » n'y est pas déjà (jamais de doublon).
- **Musique de fond libre de droits**, très bas volume (20 dB sous le son du jeu) : tes morceaux du dossier `music\` à tour de rôle, ou une ambiance générée par le script si le dossier est vide.

## Installation

Prérequis : Windows 10/11, [Python 3.11+](https://www.python.org/downloads/) (cocher « Add to PATH »), l'app Medal connectée à ton compte.

```powershell
git clone https://github.com/Senku40k8/1day1clip.git
cd 1day1clip
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy config.example.json config.json
```

- **FFmpeg** : rien à installer, `imageio-ffmpeg` fournit un binaire. Si tu préfères ton propre FFmpeg (`winget install Gyan.FFmpeg`), il est utilisé en priorité.
- **Navigateur** : Microsoft Edge (déjà présent sous Windows). Pour utiliser le Chromium de Playwright à la place : `.\.venv\Scripts\python.exe -m playwright install chromium` puis `"browser_channel": ""`.

Dans `config.json`, mets au minimum l'URL de ton profil Medal (`medal_profile_url`). Le reste est détecté automatiquement.

## Premier lancement

```powershell
# 1. Connexion TikTok (une seule fois) : une fenêtre s'ouvre, connecte-toi (QR code conseillé).
.\.venv\Scripts\python.exe main.py --login

# 2. Vérifier l'état et les prochains clips de la file
.\.venv\Scripts\python.exe main.py --status

# 3. Tester sans publier : télécharge + monte le prochain clip dans output\
.\.venv\Scripts\python.exe main.py --dry-run --force

# 4. Tester la page TikTok sans cliquer sur Publier (capture dans logs\)
.\.venv\Scripts\python.exe main.py --no-publish --force

# 5. Installer la tâche planifiée
powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1
```

## Options de la ligne de commande

| Option | Effet |
|---|---|
| *(aucune)* | Exécution normale (celle de la tâche planifiée). |
| `--login` | Ouvre le navigateur pour se connecter à TikTok ; la session est gardée dans `browser_profile\`. |
| `--dry-run` | Choisit, télécharge et monte le prochain clip dans `output\`, sans ouvrir TikTok ni modifier `state.json`. |
| `--force` | Ignore la fenêtre horaire, le quota et le délai de 8 h. **La protection Valorant reste active.** |
| `--no-publish` | Va jusqu'à la page TikTok remplie (vidéo + légende) mais ne clique pas sur Publier. |
| `--ignore-game` | Publie même si Valorant est ouvert (lancement manuel). |
| `--status` | Affiche le prochain numéro, la décision du moment, l'état de Valorant et les 10 prochains clips. |
| `--config chemin` | Utilise un autre fichier de configuration. |
| `-v` | Logs détaillés dans la console. |

Codes de sortie : `0` OK ou rien à faire, `1` erreur (nouvel essai à l'heure suivante), `2` session TikTok à refaire (`--login`).

## Planification

`setup_scheduler.ps1` crée la tâche **1day1clip** :

- lancée **toutes les heures, à l'heure pile** ; c'est le script qui décide de publier ou non, en **heure de Paris** (13h00 → 23h00). Les heures du Planificateur suivent le fuseau du PC : décider dans le script garde la bonne fenêtre même si le PC est à l'heure de Montréal, y compris pendant les semaines où l'heure d'été ne change pas à la même date ;
- lancée avec `pythonw.exe` (pas de fenêtre de console) dans ta session ;
- démarrée dès l'allumage du PC si celui-ci était éteint ;
- une seule instance à la fois.

Quand il n'y a rien à faire (clip du jour publié, hors fenêtre, Valorant ouvert), le script sort en moins d'une seconde.

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -Remove   # supprimer la tâche
```

## Règles de publication en détail

- Toutes les heures sont en heure de Paris. Le « jour de publication » bascule à 23h00.
- Le premier clip porte le numéro **#0** (`first_clip_number`) et il est dû le jour du premier post ; le #1 est dû le lendemain, etc.
- **Jour manqué** (session Valorant jusqu'à la fermeture de la fenêtre) : le lendemain, dès que Valorant est fermé, le clip en retard est publié. Le clip du jour suit au moins 8 h plus tard s'il reste du temps dans la fenêtre (ex. 13h00 puis 21h00), sinon il part le jour suivant.
- Absence longue : seuls `max_catch_up_days` jours (2 par défaut) sont rattrapés, pour ne pas enchaîner les doubles posts pendant des semaines.
- **Clip trop court** (< `min_video_seconds`, 10 s par défaut) : les clips suivants de la file sont ajoutés à la suite, toujours du plus ancien au plus récent, jusqu'à atteindre 10 s. La vidéo garde un seul numéro (`#N`) et tous les clips qu'elle contient sont enregistrés comme publiés. Un même clip (ou un original et son montage) n'apparaît jamais deux fois. S'il ne reste pas assez de clips pour atteindre 10 s, le script attend de nouveaux clips.
- Si TikTok ne confirme pas visiblement la publication après le clic sur Publier, le clip est quand même marqué comme publié (`"confirmed": false`) pour ne **jamais** poster deux fois la même vidéo. `--status` le signale : vérifie ton profil TikTok.

## D'où viennent les clips

L'app Medal tient sa bibliothèque dans `%APPDATA%\Medal\medal-<ID>.db`. Le script en lit une **copie** et n'écrit jamais dedans. Pour chaque clip, elle donne la date, le jeu (Valorant = catégorie `fW3AZxHf_c`), le fichier sur le disque et l'ID du clip sur Medal.tv.

- Fichier présent sur le disque : il est utilisé directement.
- Fichier supprimé mais clip en ligne : il est téléchargé depuis Medal.tv en 1080p dans `temp\`, puis supprimé après publication.
- **Captures d'écran exclues** : Medal met en ligne ses captures (« Instant Screenshot ») sous forme de vidéo d'1 s. Elles sont reconnues par leur type Medal (`contentType` 29) dans la bibliothèque et au téléchargement, et ne sont jamais publiées. Filet de sécurité : toute vidéo de moins de `min_clip_seconds` (1,5 s) est écartée.
- Le dossier de clips est lu dans les réglages Medal (`ClipFolder`, par exemple `C:\Medal`) et scanné en plus, pour les vidéos `*valorant*` absentes de la bibliothèque.

Limite : l'ancienne API développeur de Medal n'accepte plus de clés et le listing d'un profil exige une session Medal. Les clips en ligne connus sont donc ceux de la bibliothèque de l'app Medal de ce PC. L'URL du profil sert à sélectionner ton compte et à vérifier que chaque clip téléchargé est bien le tien.

## Configuration (`config.json`)

| Clé | Défaut | Rôle |
|---|---|---|
| `medal_profile_url` | `""` | URL de ton profil Medal (`https://medal.tv/u/pseudo`). |
| `medal_folder` | `""` | Dossier de clips ; vide = réglage Medal, puis `C:\Medal`, puis `Videos\Medal`. |
| `medal_appdata_dir` | `%APPDATA%\Medal` | Dossier de données de l'app Medal. |
| `medal_category_id` | `fW3AZxHf_c` | Identifiant Medal de Valorant. |
| `game_keyword` | `valorant` | Filtre pour le scan de dossier. |
| `prefer_edits` | `true` | Publie le montage plutôt que l'original d'un même moment. |
| `online_enabled` | `true` | Télécharge les clips absents du disque. |
| `strict_order` | `true` | Ignore un clip plus ancien que le dernier publié (ordre strict). |
| `min_clip_seconds` | `1.5` | Un clip plus court est ignoré (captures d'écran Medal). |
| `min_video_seconds` | `10` | Durée minimale d'une vidéo : les clips plus courts sont enchaînés avec les suivants (`0` = désactivé). |
| `timezone` | `Europe/Paris` | Fuseau des heures de publication (`""` = horloge du PC). |
| `start_hour` / `allowed_end_hour` | `13` / `23` | Fenêtre de publication. |
| `first_clip_number` | `0` | Numéro du tout premier clip. |
| `min_hours_between_posts` | `8` | Délai minimum entre deux posts. |
| `max_posts_per_day` | `2` | Plafond absolu, atteint seulement en rattrapage. |
| `max_catch_up_days` | `2` | Jours manqués rattrapés au maximum. |
| `caption_template` | `1 day 1 clip #{n}` + lignes invisibles + hashtags | Légende (`{n}` = numéro du clip, `\n` = retour à la ligne, `\u2800` = ligne invisible). |
| `ffmpeg_path` | `""` | Chemin de FFmpeg ; vide = PATH puis imageio-ffmpeg. |
| `video_layout` | `fill` | `fill` = plein écran (zoom + recadrage au centre), `blur` = clip entier sur fond flouté. |
| `video_crf` / `video_preset` | `20` / `medium` | Qualité / vitesse d'encodage x264. |
| `video_max_fps` | `60` | Cadence maximale. |
| `background_blur_sigma` / `background_brightness` | `12` / `-0.12` | Flou et assombrissement du fond. |
| `ffmpeg_threads` | `4` | Cœurs utilisés par FFmpeg (`0` = tous). 4 limite l'impact si tu joues pendant un montage. |
| `audio_track` | `0` | Piste audio Medal conservée (Medal enregistre parfois 2 pistes). |
| `music_enabled` | `true` | Musique de fond. |
| `music_dir` | `music` | Tes musiques libres de droits ; dossier vide = ambiance générée. |
| `music_db_below_game` | `20` | Écart entre le son moyen du jeu et la musique (plus grand = musique plus basse). |
| `tiktok_upload_url` | TikTok Studio | Page d'upload. |
| `browser_channel` | `msedge` | `msedge`, `chrome`, ou `""` (Chromium de Playwright). |
| `browser_headless` | `false` | Navigateur invisible (TikTok bloque souvent ce mode). |
| `browser_offscreen` | `true` | Ouvre la fenêtre de publication hors de l'écran : elle ne surgit pas pendant une partie (la fenêtre de `--login` reste visible). |
| `hashtag_mode` | `select` | `select` = valide les suggestions TikTok (hashtags cliquables), `plain` = texte brut. |
| `upload_timeout_minutes` | `15` | Durée max de l'upload. |
| `tiktok_check_wait_seconds` | `90` | Attente max de la vérification TikTok avant de publier (`0` = aucune). |
| `game_processes` | Valorant | Processus qui bloquent tout. |
| `riot_client_process` | `RiotClientServices.exe` | Bloque seulement quand il lance Valorant… |
| `riot_client_always_blocks` | `false` | …ou dès qu'il tourne si `true`. |
| `stop_if_game_starts` | `false` | `true` = interrompt aussi un traitement en cours si une partie démarre. |
| `state_file`, `output_dir`, `temp_dir`, `logs_dir`, `browser_profile_dir` | | Chemins (relatifs au projet). |

## `state.json`

| Champ | Contenu |
|---|---|
| `clip_number` | Numéro du **prochain** clip publié (commence à 0). |
| `last_post_at` | Date/heure du dernier post réussi. |
| `anchor` | Jour et numéro de référence pour le rythme quotidien. |
| `published` | Historique : numéro, date, durée, clips utilisés (`clips` : fichier, ID Medal, durée), légende, confirmation. |
| `skipped` | Clips écartés (supprimés ou privés sur Medal) avec la raison. |
| `events` | Derniers événements importants (publications, reports, erreurs). |

Le journal complet est dans `logs\1day1clip.log`, avec une capture d'écran TikTok à chaque publication.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## Dépannage

- **« session TikTok absente »** : relance `main.py --login`.
- **Le script ne trouve pas un élément de la page TikTok** : TikTok a modifié son interface. Regarde la capture `logs\*-error.png`, et lance `--no-publish --force` pour suivre l'upload à l'écran.
- **Hashtags modifiés par les suggestions** : le script vérifie la légende et repasse automatiquement en texte brut. Pour forcer ce mode : `"hashtag_mode": "plain"`.
- **Rien ne se publie** : `main.py --status` affiche la raison (fenêtre, délai, Valorant, file vide).
- **Le client Riot reste ouvert en permanence** : c'est normal qu'il ne bloque pas. Seuls Valorant ou un lancement de Valorant bloquent, sauf si `riot_client_always_blocks` vaut `true`.
