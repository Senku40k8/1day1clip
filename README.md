# 1 day 1 clip

Publie automatiquement **un clip Valorant par jour** à partir de ta bibliothèque Medal.tv, dans l'ordre chronologique (du plus ancien au plus récent), sur **TikTok**, puis les mêmes vidéos sur **YouTube Shorts**, **Instagram Reels** et une **Page Facebook**, **sans jamais tourner pendant que tu joues**.

```
Planificateur Windows (toutes les heures + réveil du PC à 13h01, heure de Paris)
        │
        ▼
 règles du jour ──► rien à publier / hors fenêtre (13h -> 23h, Paris) ──► sortie immédiate
        │
        ▼
 Valorant ouvert ? ──► oui : « Valorant détecté en cours d'exécution - report d'1 heure »
        │ non
        ▼
 bibliothèque Medal (disque + Medal.tv) ─► file chronologique sans doublons ni liste noire
        │
        ▼
 téléchargement si besoin ─► montage 9:16 (FFmpeg : plein écran, kill feed, titre, musique)
        │
        ▼
 TikTok Studio ─► YouTube Studio ─► Instagram ─► Facebook (Playwright) ─► state.json ─► notification
```

## Fonctionnalités

- **Anti-lag** : si `VALORANT.exe` / `VALORANT-Win64-Shipping.exe` tourne (ou le client Riot en train de lancer Valorant) au moment du lancement, le script s'arrête avant tout téléchargement, encodage ou navigateur, et réessaie l'heure suivante. Un traitement déjà commencé va jusqu'au bout **en arrière-plan** même si tu lances une partie : tout tourne en priorité basse (FFmpeg en priorité « inactive »). Pour l'interrompre dans ce cas, mets `"stop_if_game_starts": true`.
- **Fenêtre horaire en heure de Paris** : premier essai à 13h00, nouvel essai toutes les heures jusqu'à 23h00, aucun post entre 23h00 et 13h00. Le fuseau du PC n'a pas d'importance (`timezone` dans `config.json`).
- **Réveil du PC** : une tâche planifiée sort le PC de la veille à 13h01 (heure de Paris, soit 7h01 au Québec) pour publier à l'heure, puis le laisse se rendormir. Pendant une publication, le PC ne se met pas en veille.
- **Anti-spam** : 1 clip par jour sur TikTok. Un jour manqué est rattrapé dans la fenêtre suivante, avec **au moins 8 h entre deux posts** ; sinon la suite part au lendemain. Jamais plus de 2 posts par jour.
- **Sources Medal hybrides** :
  - les clips présents sur le disque (bibliothèque de l'app Medal + scan du dossier de clips) ;
  - les clips publiés sur Medal.tv mais supprimés du disque, téléchargés en 1080p le temps de la publication.
- **Déduplication** par ID Medal, ID local et nom de fichier. Un original et ses montages (`-trim-`) comptent pour un seul moment : le montage est publié, à la date de l'original. **Aucun clip n'est jamais réutilisé.**
- **Droit de veto** : `--preview` monte les prochaines vidéos pour les regarder avant leur publication, `--skip` écarte définitivement un clip (fichier `blacklist.txt`).
- **Clips trop courts enchaînés** : un clip de moins de 10 s est mis bout à bout avec les clips suivants (ordre chronologique) jusqu'à dépasser 10 s, dans une seule vidéo.
- **Vidéos longues raccourcies** : au-delà de 60 s, seule la minute la plus intense est gardée (repérée au son : tirs, kills), pour que la vidéo reste un Short / Reel.
- **Montage 9:16 plein écran** 1080x1920 pour téléphone : le clip est agrandi et recadré au centre (viseur au milieu), H.264/AAC, 60 fps si la source est en 60 fps. Avec `"video_layout": "blur"`, le clip reste entier au centre sur un fond flouté.
  - **Kill feed recopié** : le recadrage coupe le kill feed (en haut à droite du jeu) ; il est recopié en haut à droite de la vidéo verticale.
  - Pas de titre incrusté sur la vidéo : le titre Medal figure seulement dans la légende (réactivable avec `hook_enabled`).
- **Légende** : `1 day 1 clip #N – titre Medal` en première ligne, puis **5 hashtags** cachés quelques lignes plus bas derrière des lignes invisibles (caractère U+2800) : ils n'apparaissent qu'en ouvrant la description. Le `#N` du numéro contient un caractère invisible (U+2060) : il s'affiche comme du texte, pas comme un hashtag.
- **Son du jeu remonté** quand Medal l'a enregistré trop bas (fréquent : environ -41 LUFS), sans saturer.
- **Musique de fond libre de droits** (CC0), très bas volume (17 dB sous le son du jeu), **une musique différente par vidéo** : voir [Musique](#musique).
- **Multi-plateforme** : YouTube, Instagram et Facebook reprennent les vidéos publiées sur TikTok, **avec le même numéro**, à partir du #0. Leur retard est rattrapé à **2 vidéos par jour** (au moins 2 h d'écart), puis elles suivent TikTok au rythme d'une par jour.
- **Sécurité des comptes** : la chaîne YouTube, le compte Instagram et la Page Facebook sont vérifiés avant chaque publication ; en cas de doute, rien n'est publié. Voir [Plateformes](#plateformes-et-sécurité-des-comptes).
- **Notifications** : une petite fenêtre en bas à droite de l'écran résume chaque publication ou problème. Elle ne passe pas par les notifications Windows (elle marche même si elles sont désactivées), n'apparaît jamais pendant une partie de Valorant et ne prend pas le focus.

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

Dans `config.json`, mets au minimum l'URL de ton profil Medal (`medal_profile_url`). Pour publier ailleurs que sur TikTok, renseigne aussi le compte de chaque plateforme (voir [Plateformes](#plateformes-et-sécurité-des-comptes)) puis ajoute-la à `platforms`.

## Premier lancement

```powershell
# 1. Connexion (une seule fois) : une fenêtre s'ouvre avec un onglet par site.
#    Connecte-toi toi-même dans chaque onglet, puis ferme la fenêtre.
.\.venv\Scripts\python.exe main.py --login
.\.venv\Scripts\python.exe main.py --login instagram     # un seul site

# 2. Vérifier l'état, les décisions par plateforme et les prochains clips
.\.venv\Scripts\python.exe main.py --status

# 3. Regarder les 3 prochaines vidéos avant publication (dans output\)
.\.venv\Scripts\python.exe main.py --preview

# 4. Tester une plateforme sans cliquer sur Publier (capture dans logs\)
.\.venv\Scripts\python.exe main.py --no-publish --force --platforms youtube

# 5. Installer les tâches planifiées (essai horaire + réveil du PC)
powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1
```

Le script ne demande et ne stocke **jamais** tes identifiants : tu te connectes toi-même dans la fenêtre de `--login`, et la session est gardée dans `browser_profile\` (dossier local, non versionné).

## Options de la ligne de commande

| Option | Effet |
|---|---|
| *(aucune)* | Exécution normale (celle de la tâche planifiée). |
| `--login [plateformes]` | Ouvre le navigateur pour te connecter (toutes les plateformes, ou celles indiquées : `tiktok youtube instagram facebook`). |
| `--status` | Prochain numéro, décision du moment pour chaque plateforme, retard à rattraper, état de Valorant, prochains clips, publications à vérifier. |
| `--preview [N]` | Monte les N prochaines vidéos (3 par défaut) dans `output\` pour les regarder, sans rien publier. |
| `--skip CLIP…` | Ne jamais publier ces clips : ID Medal, lien Medal ou nom de fichier (ajoutés à `blacklist.txt`). |
| `--dry-run` | Choisit et monte les prochaines vidéos, sans ouvrir de navigateur ni modifier `state.json`. |
| `--force` | Ignore la fenêtre horaire, le quota et les délais. **La protection Valorant reste active.** |
| `--no-publish` | Remplit les formulaires de publication (vidéo, légende, options) mais ne clique pas sur Publier. Le brouillon YouTube créé est supprimé. |
| `--platforms P…` | Limite cette exécution à ces plateformes. |
| `--ignore-game` | Publie même si Valorant est ouvert (lancement manuel). |
| `--config chemin` | Utilise un autre fichier de configuration. |
| `-v` | Logs détaillés dans la console. |

Codes de sortie : `0` OK ou rien à faire, `1` erreur (nouvel essai à l'heure suivante), `2` session à refaire (`--login`).

## Planification

`setup_scheduler.ps1` crée deux tâches :

- **1day1clip**, lancée **toutes les heures, à l'heure pile** ; c'est le script qui décide de publier ou non, en **heure de Paris** (13h00 → 23h00). Elle démarre dès l'allumage du PC si celui-ci était éteint. Quand il n'y a rien à faire (tout est publié, hors fenêtre, Valorant ouvert), le script sort en moins d'une seconde.
- **1day1clip-reveil**, qui **sort le PC de la veille** à 13h01, heure de Paris (7h01 au Québec, 8h01 les quelques semaines où l'heure d'été ne change pas à la même date des deux côtés de l'Atlantique), et à 15h45 quand YouTube, Instagram ou Facebook sont activés (2e vidéo du rattrapage). Les heures sont calculées pour environ 4 ans : relance `setup_scheduler.ps1` d'ici là, ou après avoir changé `start_hour`, `timezone` ou `platforms`.

Les deux tâches tournent avec `pythonw.exe` (pas de fenêtre de console) dans ta session, une seule exécution à la fois.

Le réveil ne fonctionne que si le PC est **en veille** (pas éteint) et **branché sur secteur** : Windows désactive par défaut les minuteurs de réveil sur batterie (Options d'alimentation > Veille > Autoriser les minuteurs de réveil). Au réveil, le script attend le Wi-Fi (`wait_network_seconds`) puis empêche la mise en veille jusqu'à la fin de la publication.

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -NoWake   # sans réveil du PC
powershell -ExecutionPolicy Bypass -File .\setup_scheduler.ps1 -Remove   # supprimer les tâches
```

## Plateformes et sécurité des comptes

Les autres plateformes publient les vidéos déjà publiées sur TikTok, dans l'ordre et avec le même numéro. Une vidéo qui ne peut plus être remontée (clip supprimé de Medal) est passée et signalée ; une vidéo dont un clip est dans la liste noire (`--skip`) est passée aussi.

**YouTube (Shorts)**, via YouTube Studio :

- `youtube_channel_id` : identifiant de la chaîne (`UC…`, visible dans l'URL de YouTube Studio). La publication est refusée si la chaîne active est différente.
- Titre `1 day 1 clip #N – titre`, description avec les hashtags, « Non, elle n'est pas conçue pour les enfants », contenu modifié « Non », visibilité **Publique**.
- La case **« Publier dans le flux Abonnements et informer les abonnés » est décochée** à chaque Short (`youtube_notify_subscribers`).
- Si YouTube vérifie encore les droits d'auteur au moment de publier (« Votre contenu est toujours en cours de vérification »), le script clique « Publier quand même », comme pour la vérification de TikTok.
- Avant d'envoyer, le script vérifie que « 1 day 1 clip #N » n'est pas déjà dans la liste des Shorts. Si une étape échoue avant le clic sur Publier, le brouillon privé créé par YouTube est supprimé.

**Instagram (Reels)** :

- `instagram_account` : le compte sur lequel publier. Le script **ne change jamais de compte** : si plusieurs comptes partagent la session, bascule toi-même sur le bon dans la fenêtre de `--login`.
- Trois contrôles avant le clic sur Partager : la page du profil doit afficher « Modifier le profil » (le compte actif est bien celui-là), le formulaire doit afficher ce nom et aucun compte de `instagram_forbidden_accounts`, et l'identifiant de session ne doit pas avoir changé entre-temps. Au moindre doute, rien n'est publié.
- L'option **« Partager sur Facebook »** (qui publierait sur un profil Facebook personnel) et la mention IA sont toujours désactivées.

**Facebook (Reels d'une Page)** :

- `facebook_page_id` : identifiant numérique de la Page (`profile.php?id=…`). La vidéo est publiée **en tant que Page**, jamais sur le profil personnel : le script bascule sur la Page si besoin et vérifie l'identité active avant l'envoi et juste avant le clic sur Publier.
- « Booster la publication », la mention IA et le partage en story restent désactivés. Le script attend la fin de l'envoi du fichier avant de publier.

**Anti-doublon commun** : juste avant le clic final, le script note l'envoi en cours dans `state.json`. Si le programme s'arrête ou qu'une erreur survient après ce clic, la vidéo est comptée comme envoyée (« à vérifier ») au lieu d'être renvoyée. Après 3 échecs de suite sur une plateforme, elle est mise en pause 3 h (les autres continuent).

## Règles de publication en détail

- Toutes les heures sont en heure de Paris. Le « jour de publication » bascule à 23h00.
- Le premier clip porte le numéro **#0** (`first_clip_number`) et il est dû le jour du premier post ; le #1 est dû le lendemain, etc.
- **Jour manqué** (session Valorant jusqu'à la fermeture de la fenêtre) : le lendemain, dès que Valorant est fermé, le clip en retard est publié. Le clip du jour suit au moins 8 h plus tard s'il reste du temps dans la fenêtre (ex. 13h00 puis 21h00), sinon il part le jour suivant.
- Absence longue : seuls `max_catch_up_days` jours (2 par défaut) sont rattrapés, pour ne pas enchaîner les doubles posts pendant des semaines.
- **Clip trop court** (< `min_video_seconds`, 10 s par défaut) : les clips suivants de la file sont ajoutés à la suite, toujours du plus ancien au plus récent, jusqu'à atteindre 10 s. La vidéo garde un seul numéro (`#N`) et tous les clips qu'elle contient sont enregistrés comme publiés. S'il ne reste pas assez de clips pour atteindre 10 s, le script attend de nouveaux clips.
- **Vidéo trop longue** (> `max_video_seconds`, 60 s par défaut) : la partie la plus intense est gardée ; pour plusieurs clips enchaînés, c'est le plus long qui est raccourci.
- **YouTube / Instagram / Facebook** : au plus `secondary_max_posts_per_day` vidéos par jour (2) et `secondary_min_hours_between_posts` heures d'écart (2), dans la même fenêtre 13h → 23h.
- Si une plateforme ne confirme pas visiblement la publication après le clic final, la vidéo est quand même marquée comme publiée (`"confirmed": false`) pour ne **jamais** poster deux fois la même vidéo. `--status` et la notification le signalent : vérifie ton profil.

## D'où viennent les clips

L'app Medal tient sa bibliothèque dans `%APPDATA%\Medal\medal-<ID>.db`. Le script en lit une **copie** et n'écrit jamais dedans. Pour chaque clip, elle donne la date, le jeu (Valorant = catégorie `fW3AZxHf_c`), le titre, le fichier sur le disque et l'ID du clip sur Medal.tv.

- Fichier présent sur le disque : il est utilisé directement.
- Fichier supprimé mais clip en ligne : il est téléchargé depuis Medal.tv en 1080p dans `temp\`, puis supprimé après publication.
- **Titre** : celui que tu as donné au clip dans Medal (ou celui de l'original pour un montage). Les titres génériques (« Untitled », nom de fichier Medal…) sont ignorés.
- **Captures d'écran exclues** : Medal met en ligne ses captures (« Instant Screenshot ») sous forme de vidéo d'1 s. Elles sont reconnues par leur type Medal (`contentType` 29) dans la bibliothèque et au téléchargement, et ne sont jamais publiées. Filet de sécurité : toute vidéo de moins de `min_clip_seconds` (1,5 s) est écartée.
- Le dossier de clips est lu dans les réglages Medal (`ClipFolder`, par exemple `C:\Medal`) et scanné en plus, pour les vidéos `*valorant*` absentes de la bibliothèque.

Limite : l'ancienne API développeur de Medal n'accepte plus de clés, le listing d'un profil exige une session Medal, et la fonction « Partager » de Medal ne permet pas de publier automatiquement. Les clips en ligne connus sont donc ceux de la bibliothèque de l'app Medal de ce PC. L'URL du profil sert à sélectionner ton compte et à vérifier que chaque clip téléchargé est bien le tien.

## Configuration (`config.json`)

Les clés absentes prennent leur valeur par défaut ; `config.example.json` les liste toutes.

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
| `max_video_seconds` | `60` | Au-delà, seule la partie la plus intense est gardée (`0` = jamais raccourcir). |
| `blacklist_file` | `blacklist.txt` | Clips à ne jamais publier (un ID Medal, lien ou nom de fichier par ligne, `#` = commentaire). |
| `timezone` | `Europe/Paris` | Fuseau des heures de publication (`""` = horloge du PC). |
| `start_hour` / `allowed_end_hour` | `13` / `23` | Fenêtre de publication. |
| `first_clip_number` | `0` | Numéro du tout premier clip. |
| `min_hours_between_posts` | `8` | Délai minimum entre deux posts TikTok. |
| `max_posts_per_day` | `2` | Plafond absolu TikTok, atteint seulement en rattrapage. |
| `max_catch_up_days` | `2` | Jours manqués rattrapés au maximum. |
| `hashtags` | 5 par plateforme | `{"tiktok": [...], "youtube": [...], ...}` ou une seule liste pour toutes ; 5 au maximum sont utilisés. |
| `caption_blank_lines` | `4` | Lignes invisibles entre la 1re ligne et les hashtags. |
| `hook_enabled` | `false` | Titre Medal incrusté dans les 3 premières secondes (désactivé : le titre est déjà dans la légende). |
| `killfeed_overlay` | `true` | Kill feed recopié en haut à droite (mode `fill`). |
| `ffmpeg_path` | `""` | Chemin de FFmpeg ; vide = PATH puis imageio-ffmpeg. |
| `video_layout` | `fill` | `fill` = plein écran (zoom + recadrage au centre), `blur` = clip entier sur fond flouté. |
| `video_crf` / `video_preset` | `20` / `medium` | Qualité / vitesse d'encodage x264. |
| `video_max_fps` | `60` | Cadence maximale. |
| `background_blur_sigma` / `background_brightness` | `12` / `-0.12` | Flou et assombrissement du fond (mode `blur`). |
| `ffmpeg_threads` | `4` | Cœurs utilisés par FFmpeg (`0` = tous). 4 limite l'impact si tu joues pendant un montage. |
| `audio_track` | `0` | Piste audio Medal conservée (Medal enregistre parfois 2 pistes). |
| `music_enabled` | `true` | Musique de fond. |
| `music_dir` | `music` | Dossier des musiques libres de droits ; vide = ambiance générée. |
| `game_audio_target_db` | `-24` | Medal enregistre souvent le jeu très bas : son du jeu remonté vers ce volume moyen (sans saturer), `0` = jamais. |
| `music_db_below_game` | `17` | Écart entre le son moyen du jeu (après remontée) et la musique (plus grand = musique plus basse). |
| `platforms` | `["tiktok"]` | Plateformes actives : `tiktok`, `youtube`, `instagram`, `facebook`. |
| `secondary_max_posts_per_day` | `2` | Vidéos par jour au maximum sur YouTube / Instagram / Facebook (rattrapage). |
| `secondary_min_hours_between_posts` | `2` | Écart minimum entre deux vidéos sur une même plateforme. |
| `youtube_channel_id` | `""` | Chaîne autorisée (`UC…`) ; vide = publication YouTube refusée. |
| `youtube_notify_subscribers` | `false` | `false` = décoche « Publier dans le flux Abonnements ». |
| `instagram_account` | `""` | Compte Instagram autorisé (sans `@`) ; vide = publication refusée. |
| `instagram_forbidden_accounts` | `[]` | Comptes sur lesquels ne **jamais** publier, même s'ils partagent la session. |
| `facebook_page_id` / `facebook_page_name` | `""` | Page Facebook (identifiant numérique) ; vide = publication refusée. |
| `notifications` | `true` | Fenêtre de résumé en bas à droite de l'écran. |
| `wait_network_seconds` | `90` | Au réveil du PC, attente du réseau avant de commencer. |
| `tiktok_upload_url` | TikTok Studio | Page d'upload. |
| `browser_channel` | `msedge` | `msedge`, `chrome`, ou `""` (Chromium de Playwright). |
| `browser_headless` | `false` | Navigateur invisible (les sites bloquent souvent ce mode). |
| `browser_offscreen` | `true` | Ouvre la fenêtre de publication hors de l'écran : elle ne surgit pas pendant une partie (la fenêtre de `--login` reste visible). |
| `hashtag_mode` | `select` | TikTok : `select` = valide les suggestions (hashtags cliquables), `plain` = texte brut. |
| `upload_timeout_minutes` | `15` | Durée max d'un upload. |
| `tiktok_check_wait_seconds` | `90` | Attente max de la vérification TikTok avant de publier (`0` = aucune). |
| `game_processes` | Valorant | Processus qui bloquent tout. |
| `riot_client_process` | `RiotClientServices.exe` | Bloque seulement quand il lance Valorant… |
| `riot_client_always_blocks` | `false` | …ou dès qu'il tourne si `true`. |
| `stop_if_game_starts` | `false` | `true` = interrompt aussi un traitement en cours si une partie démarre. |
| `state_file`, `output_dir`, `temp_dir`, `logs_dir`, `browser_profile_dir` | | Chemins (relatifs au projet). |

## `state.json`

| Champ | Contenu |
|---|---|
| `clip_number` | Numéro du **prochain** clip publié sur TikTok (commence à 0). |
| `last_post_at` | Date/heure du dernier post TikTok réussi. |
| `anchor` | Jour et numéro de référence pour le rythme quotidien. |
| `published` | Historique TikTok : numéro, date, durée, titre, clips utilisés (`clips` : fichier, ID Medal, durée, début), légende, confirmation. |
| `skipped` | Clips écartés (supprimés ou privés sur Medal) avec la raison. |
| `platforms` | Pour YouTube, Instagram et Facebook : vidéos publiées (`posted` : numéro, date, confirmation, lien) et passées (`skipped`). |
| `failures` | Échecs consécutifs par plateforme (pause de 3 h après 3 échecs). |
| `submitting` | Envoi en cours (clic final), pour ne jamais renvoyer une vidéo après un arrêt brutal. |
| `events` | Derniers événements importants (publications, reports, erreurs). |

Le journal complet est dans `logs\1day1clip.log`, avec une capture d'écran à chaque publication.

## Musique

Le dossier `music\` contient 20 morceaux **CC0 (domaine public)** d'[OpenGameArt.org](https://opengameart.org), listés avec leur empreinte dans `music\sources.json` et téléchargés automatiquement s'ils manquent. Chaque vidéo a son morceau (ordre mélangé à chaque cycle, jamais deux fois le même d'affilée), qui démarre à un endroit différent. Tu peux ajouter tes propres morceaux libres de droits dans ce dossier.

Merci aux auteurs (CC0, aucune attribution requise) :

- [T & T Free Cyberpunk Pack](https://opengameart.org/content/t-t-free-cyberpunk-pack) – tricksntraps
- [lofi Compilation](https://opengameart.org/content/lofi-compilation) et [Free Run](https://opengameart.org/content/free-run-8-bitish) – TAD
- [Chill lofi inspired](https://opengameart.org/content/chill-lofi-inspired) – omfgdude
- [Fast fight / battle music](https://opengameart.org/content/fast-fight-battle-music) – Bonsaiheldin
- [Cyberpunk Moonlight Sonata](https://opengameart.org/content/cyberpunk-moonlight-sonata) – Joth
- [Battle Theme](https://opengameart.org/content/battle-theme-0) – Wolfgang_

## Notifications

Après une exécution qui a publié quelque chose ou rencontré un problème, une petite fenêtre s'affiche 20 s en bas à droite de l'écran (clic pour la fermer). Elle attend que la session soit déverrouillée, que tu utilises le PC et que Valorant soit fermé (jusqu'à 12 h), et ne prend jamais le focus. Une erreur n'est signalée qu'au premier échec et au moment de la pause, pas toutes les heures. Les essais manuels (`--no-publish`, `--dry-run`, `--preview`) n'en affichent pas. Test : `.\.venv\Scripts\python.exe -m clipbot.notify --test`. Pour les couper : `"notifications": false`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## Dépannage

- **« session … absente »** ou code de sortie `2` : relance `main.py --login` (ou `--login youtube`…).
- **« publication refusée » (compte)** : le compte actif n'est pas celui de `config.json`. Ouvre `--login`, bascule toi-même sur le bon compte (ou la bonne Page), ferme la fenêtre.
- **Le script ne trouve pas un élément d'une page** : le site a modifié son interface. Regarde la capture `logs\*-error.png`, et lance `--no-publish --force --platforms …` pour suivre la préparation.
- **Hashtags TikTok modifiés par les suggestions** : le script vérifie la légende et repasse automatiquement en texte brut. Pour forcer ce mode : `"hashtag_mode": "plain"`.
- **Rien ne se publie** : `main.py --status` affiche la raison pour chaque plateforme (fenêtre, délai, pause après échecs, Valorant, file vide).
- **Le PC ne se réveille pas** : il doit être en veille (pas éteint) et branché ; vérifie « Autoriser les minuteurs de réveil » dans les options d'alimentation. Le script se rattrape de toute façon à la prochaine heure où le PC est allumé.
- **Un clip ne doit pas être publié** : `main.py --skip <ID ou lien Medal>`.
- **Le client Riot reste ouvert en permanence** : c'est normal qu'il ne bloque pas. Seuls Valorant ou un lancement de Valorant bloquent, sauf si `riot_client_always_blocks` vaut `true`.
