# Agent d'impression du terminal serveur (Ciontek Z100C)

Appli Android qui imprime les bons cuisine sur l'imprimante intégrée du terminal du serveur.
Elle fait le même travail que l'agent Windows du comptoir : elle interroge
`POST /api/v1/print-agent/poll` toutes les 2 s avec le jeton de son terminal, imprime, puis rend
le résultat. La caisse reste ouverte dans Chrome sur le même terminal.

- Un bon envoyé depuis le navigateur relié au terminal sort **seulement** sur ce terminal.
- Le comptoir l'imprime à sa place si le terminal ne peut pas : éteint, sans papier, bon non pris
  au bout de 20 s, ou impression en échec.
- Le ticket est dessiné en image (384 points, grille de 32 colonnes) pour sortir comme celui de
  l'imprimante du comptoir, puis envoyé avec le SDK du fabricant (`Lib_PrnLogo`).

## Compiler

Prérequis : JDK 17 et le SDK Android (plateforme 34, build-tools 34) dans `~/Android/Sdk`.

```bash
echo "sdk.dir=$HOME/Android/Sdk" > local.properties
./scripts/fetch-sdk.sh            # terminal branché en USB : récupère libPosApi-C.so (non versionnée)
./gradlew testDebugUnitTest assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

`fetch-sdk.sh` prend la bibliothèque dans l'appli de démonstration installée d'usine
(`com.a26c.demo`, 32 bits `armeabi-v7a`).

## Mettre en service un terminal

Une fois pour toutes sur le poste : `./scripts/fetch-sdk.sh` puis `./gradlew assembleRelease`
(toujours compiler sur le **même poste** : l'APK est signé avec sa clé de debug, une autre clé
empêcherait les mises à jour), et garder l'APK de Chrome 119 arm64 Android 7.0+.

Sur chaque terminal, débogage USB autorisé et branché :

1. Dans Chrome sur le terminal, ouvrir l'espace salle, connecter un serveur, et relever
   l'identifiant en bas de son menu (`salle-…`).
2. Administration → Périphériques & Impression → **Terminaux d'impression** → Nouveau terminal :
   nom + identifiant ; copier le jeton (affiché une seule fois).
3. Lancer le script, qui demande d'abord le jeton (le coller à cette question, pas avant), vérifie
   le terminal, règle le fuseau Abidjan, installe Chrome 119 si besoin (signature Google vérifiée),
   installe l'agent, l'exempte de l'économie de batterie, saisit l'adresse et le jeton (demandé
   sans être affiché) et propose un ticket de test :

   ```bash
   ./scripts/install-terminal.sh --chrome ~/chemin/chrome-119-arm64.apk
   ```

   Options : `--apk` (autre APK de l'agent), `--api` (autre adresse que la prod).
4. Vérifier dans l'administration que le terminal est « Prêt », faire un envoi en cuisine depuis
   le terminal (il sort sur le terminal), puis agent arrêté (il sort au comptoir dans les 20 s).

L'agent redémarre tout seul à l'allumage du terminal. Il garde le processeur et le Wi-Fi éveillés.

## Dépannage

| Constat | Cause |
|---|---|
| État `-1` | Plus de papier |
| État `-2` / `-3` | Imprimante trop chaude / batterie trop faible |
| État `-1002` | L'imprimante ne répond pas : module éteint (après un redémarrage, l'agent le rallume avec `Sys.Lib_Setpower(1)`), ou police non réglée avant l'état |
| « Caisse injoignable (SSLHandshakeException) » | Android 7.0 ne connaît pas les racines Let's Encrypt : l'appli embarque ISRG Root X1/X2 (`res/raw`, `network_security_config.xml`) ; à mettre à jour si Let's Encrypt change de racine |
| « Jeton refusé (401) » | Jeton mal collé ou révoqué : révoquer le terminal, en créer un nouveau, relancer le script et coller le jeton **à la première question** |
| Aucun journal de l'appli | Le terminal filtre les journaux (`log.tag=E`) : `adb shell setprop log.tag.PrinterDriver V` |
| Voir le dernier ticket (build debug) | `adb exec-out run-as com.osisgroup.printagent cat cache/last-ticket.png > ticket.png` |
