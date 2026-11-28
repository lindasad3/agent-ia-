# Accéder à l'application de l'agent

Identifiant : `admin`. Mot de passe : sur le VPS, `Select-String FXA_API_PASSWORD C:\AgentIAForex\.env`.

## 1. Depuis le VPS (immédiat)

Dans le Bureau à distance, ouvrez le navigateur (Edge) : **http://127.0.0.1:8000**.

## 2. Depuis votre téléphone et votre ordinateur (HTTPS, ~5 minutes)

1. Sur **https://www.duckdns.org** : connexion avec Google ou GitHub → ajoutez un sous-domaine (ex. `monagentfx`)
   → copiez le **token** affiché en haut de la page.
2. Sur le VPS (PowerShell administrateur) :
   ```powershell
   powershell -ExecutionPolicy Bypass -File C:\AgentIAForex\deploy\windows\enable_https.ps1
   ```
   Le script relie `monagentfx.duckdns.org` à l'IP du VPS, installe Caddy (certificat HTTPS automatique Let's
   Encrypt), ouvre les ports 80/443 et démarre le tout automatiquement à chaque redémarrage.
3. Ouvrez **https://monagentfx.duckdns.org** sur le téléphone ou n'importe quel ordinateur.
4. Installer comme une application :
   - iPhone (Safari) : bouton **Partager** → **Sur l'écran d'accueil** ;
   - Android (Chrome) : menu **⋮** → **Installer l'application**.

## Sécurité

- L'application est protégée par mot de passe (haché), jeton de session de 12 h, blocage après 8 essais ratés.
- Gardez le mot de passe généré (long et aléatoire). Pour le changer : `.venv\Scripts\python.exe scripts\setup.py secrets`
  (régénère si la valeur est vide), ou modifiez `FXA_API_PASSWORD` dans `.env`, puis redémarrez l'agent.
- Les identifiants MT5 et le token Telegram ne sont jamais exposés par l'application.

## Problèmes fréquents

| Symptôme | Solution |
|---|---|
| `DuckDNS a refusé la mise à jour` | Sous-domaine ou token mal copié |
| Pas de réponse HTTPS après 3 minutes | Agent arrêté ? (`http://127.0.0.1:8000` sur le VPS) ; pare-feu Contabo activé dans le panneau client : autorisez 80 et 443 |
| « Ajouter à l'écran d'accueil » absent | Utilisez Safari sur iPhone, Chrome sur Android, et l'adresse en **https** |
