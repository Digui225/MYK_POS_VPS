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

1. Chrome 119 sur le terminal (la caisse a besoin de Chrome 111 ou plus ; Android 7 s'arrête à 119).
2. Ouvrir l'espace salle dans Chrome et relever l'identifiant de l'appareil (`salle-…`).
3. Créer le terminal d'impression relié à ce navigateur (rôle ADMIN) :
   `POST /api/v1/printing/terminals` `{"name": "Z100C Koffi", "device_id": "salle-…"}`
   ou `docker compose exec caisse-api python -m caisse.cli create-print-terminal --name "Z100C Koffi" --device salle-…`.
   Le jeton `pt_…` n'est affiché qu'une fois.
4. Dans l'appli « Imprimante OsisPos » : adresse de la caisse, jeton, « Enregistrer et démarrer »,
   puis « Ticket de test ».

L'agent redémarre tout seul à l'allumage du terminal. Il garde le processeur et le Wi-Fi éveillés.

## Dépannage

| Constat | Cause |
|---|---|
| État `-1` | Plus de papier |
| État `-2` / `-3` | Imprimante trop chaude / batterie trop faible |
| État `-1002` | L'imprimante ne répond pas : le SDK exige `Lib_PrnInit` puis la police avant l'état |
| Aucun journal de l'appli | Le terminal filtre les journaux (`log.tag=E`) : `adb shell setprop log.tag.PrinterDriver V` |
| Voir le dernier ticket (build debug) | `adb exec-out run-as com.osisgroup.printagent cat cache/last-ticket.png > ticket.png` |
