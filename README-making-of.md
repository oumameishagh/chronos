# Making-of automatisé — Nuit de l'Info 2026

Un robot (GitHub Action) raconte votre nuit tout seul :
- **rattrapage** : il transforme les commits déjà faits en posts ;
- à chaque **push**, un post illustré écrit par l'IA ;
- à chaque **échec de CI**, un post « échec » ;
- **toutes les 2 h**, un reel vertical de 30 s avec voix off ;
- **au matin**, le timelapse de toute la nuit.

Tout s'affiche sur une page web en direct (GitHub Pages), et sur Discord si tu le veux.

## Fichiers

| Fichier | Rôle |
|---|---|
| `.github/workflows/making-of.yml` | Déclenche le robot |
| `makingof/scripts/makingof.py` | Fabrique les posts, images, reels, timelapse |
| `makingof/prompts/accroche.md` | Le personnage du narrateur (**à personnaliser**) |
| `makingof/theme.json` | Ton design system : couleurs, polices, logo, nom d'équipe |
| `makingof/web/index.html` | La page « Making-of en direct » |

## Installation

1. Copie `.github/` et `makingof/` à la racine du dépôt, puis `git add . && git commit -m "making-of" && git push`.
2. **Rattrapage** : *Actions → making-of → Run workflow*, `kind` = `backfill`.
3. **Page publique** : *Settings → Pages → Deploy from a branch → `making-of` / `(root)` → Save*.

Pour l'IA gratuite, crée une clé **Groq** (voir ci-dessous).

## Choisir l'IA (facultatif)

*Settings → Secrets and variables → Actions*

| IA | Variable `LLM_PROVIDER` | Secret à ajouter | Prix |
|---|---|---|---|
| Groq | `groq` (défaut) | `GROQ_API_KEY` | gratuit, sans carte bancaire (avec limites d'usage) |
| DeepSeek | `deepseek` | `DEEPSEEK_API_KEY` | payant, très bon marché |
| Claude | `anthropic` | `ANTHROPIC_API_KEY` | payant |

Si l'IA ne répond pas, le robot continue en mode dégradé avec le message de commit brut.

## Recevoir les posts sur un canal Telegram

1. Dans Telegram, ouvre **@BotFather** → `/newbot` → choisis un nom → copie le **token** donné.
2. Crée ton **canal** (public, par ex. `@makingof_monequipe`).
3. Dans le canal : *Administrateurs → Ajouter un administrateur* → ajoute ton bot (droit « Publier des messages »).
4. Sur GitHub, *Settings → Secrets and variables → Actions* :
   - onglet **Secrets** : `TELEGRAM_BOT_TOKEN` = le token de BotFather ;
   - onglet **Variables** : `TELEGRAM_CHAT_ID` = `@makingof_monequipe` (le nom public du canal, avec le @).

Chaque post arrive avec son image, chaque reel avec sa vidéo. Les posts de rattrapage commencent par ⏪.

## Autres réglages facultatifs

- Variable `SITE_URL` : l'adresse de votre site, pour les captures d'écran.
- Secret `DISCORD_WEBHOOK` : pour publier aussi sur Discord.
- Variable `MODEL` : pour changer de modèle d'IA.

## Design system

Modifie `makingof/theme.json`. Mets tes polices `.ttf` dans `makingof/fonts/` (champs `police` et `police_gras`)
et ton logo `.png` dans `makingof/` (champ `logo`). Les couleurs s'appliquent aux images, aux vidéos et à la page.

## Au matin

*Run workflow* avec `kind` = `timelapse`.

## Sécurité

- Les fichiers `.env`, `.pem`, `.key` et les lockfiles ne sont jamais envoyés à l'IA.
- Les `api_key=… / token=… / password=…` présents dans le diff sont masqués avant envoi.
- Dépôt public = page publique : ne committez rien de privé.
