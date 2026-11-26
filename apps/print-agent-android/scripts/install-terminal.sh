#!/usr/bin/env bash
# Installe et configure un terminal serveur Ciontek Z100C branché en USB (débogage USB autorisé).
#
#   ./scripts/install-terminal.sh [--chrome chrome119.apk] [--apk app-release.apk] [--api URL]
#
# Étapes : vérification du terminal, fuseau Abidjan, Chrome 119 (signature Google vérifiée),
# agent d'impression, exemption d'économie de batterie, adresse + jeton de l'agent, ticket de test.
# Le jeton (créé dans Administration → Impression → Terminaux d'impression) est demandé sans
# être affiché ni gardé dans l'historique.
set -euo pipefail
cd "$(dirname "$0")/.."

API_URL="https://caisse.osispos.com"
AGENT_APK="app/build/outputs/apk/release/app-release.apk"
CHROME_APK=""
PKG="com.osisgroup.printagent"
CHROME_MIN=119
# Certificat de signature de Google Chrome (SHA-256), le même que celui du Chrome d'usine
CHROME_CERT="f0fd6c5b410f25cb25c3b53346c8972fae30f8ee7411df910480ad6b2d60db83"
APKSIGNER="${ANDROID_HOME:-$HOME/Android/Sdk}/build-tools/34.0.0/apksigner"

while [ $# -gt 0 ]; do
  case "$1" in
    --chrome) CHROME_APK="$2"; shift 2 ;;
    --apk) AGENT_APK="$2"; shift 2 ;;
    --api) API_URL="${2%/}"; shift 2 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "Option inconnue : $1" >&2; exit 2 ;;
  esac
done

# adb lit son entrée standard : sans cela, il avalerait les réponses tapées au clavier
adb() { command adb "$@" </dev/null; }

step() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok() { printf '  \033[32mOK\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!!\033[0m %s\n' "$*"; }
die() { printf '  \033[31mÉCHEC\033[0m %s\n' "$*" >&2; exit 1; }
ask() { local answer; read -r -p "  $1 [o/N] " answer; [[ "$answer" =~ ^[oOyY] ]]; }

# Clique au centre de l'élément dont le texte (ou l'identifiant) correspond, d'après l'écran courant.
ui_dump() { adb shell uiautomator dump /sdcard/ui.xml >/dev/null 2>&1; adb shell cat /sdcard/ui.xml; }
ui_bounds() { # $1 = motif sur la ligne de l'élément ; $2 = n-ième occurrence (1 par défaut)
  ui_dump | tr '>' '\n' | grep -E "$1" | sed -n "${2:-1}p" | grep -o 'bounds="\[[0-9]*,[0-9]*\]\[[0-9]*,[0-9]*\]"' | grep -o '[0-9]*' | tr '\n' ' '
}
scroll_down() { adb shell input swipe 360 900 360 300 250; sleep 1; }
ui_tap() {
  local b; b=$(ui_bounds "$1" "${2:-1}")
  [ -n "$b" ] || return 1
  set -- $b
  adb shell input tap $(( ($1 + $3) / 2 )) $(( ($2 + $4) / 2 ))
}

# --- 1. Terminal ------------------------------------------------------------------------------
step "1. Terminal branché"
[ "$(adb get-state 2>/dev/null || true)" = "device" ] \
  || die "Aucun terminal en débogage USB (Options pour les développeurs → Débogage USB, puis accepter sur l'écran)"
[ "$(adb devices | grep -c 'device$')" -eq 1 ] || die "Plusieurs appareils branchés : n'en garder qu'un"
MODEL=$(adb shell getprop ro.product.model | tr -d '\r')
ANDROID=$(adb shell getprop ro.build.version.release | tr -d '\r')
ok "$MODEL, Android $ANDROID"
[ "$MODEL" = "Z100C" ] || warn "Ce n'est pas un Z100C : l'imprimante intégrée peut ne pas répondre"
adb shell pm path com.a26c.demo >/dev/null 2>&1 \
  || warn "Appli de démonstration Ciontek absente (sans effet si l'APK de l'agent est déjà compilé)"

# --- Jeton, demandé tout de suite : coller pendant une étape longue l'afficherait en clair -------
step "Jeton du terminal"
echo "  Dans l'administration (Impression → Terminaux d'impression → Nouveau terminal), créer le"
echo "  terminal avec l'identifiant affiché en bas du menu du serveur (salle-…), puis copier le jeton."
TOKEN=""
while [[ ! "$TOKEN" =~ ^pt_[A-Za-z0-9_-]{20,}$ ]]; do
  read -r -t 0.1 -s -n 10000 _ 2>/dev/null || true # oublie ce qui a été tapé en avance
  read -r -s -p "  Jeton (pt_…, non affiché) : " TOKEN; echo
  TOKEN="${TOKEN//[[:space:]]/}"
  [[ "$TOKEN" =~ ^pt_[A-Za-z0-9_-]{20,}$ ]] || echo "  Le jeton commence par pt_ et ne contient que lettres, chiffres, - et _"
done
ok "Jeton reçu (${#TOKEN} caractères)"

# --- 2. Fuseau horaire -------------------------------------------------------------------------
step "2. Fuseau horaire"
TZ_NOW=$(adb shell getprop persist.sys.timezone | tr -d '\r')
if [ "$TZ_NOW" != "Africa/Abidjan" ]; then
  # Le Z100C laisse adb écrire la propriété ; la liste d'Android 7 n'a pas Abidjan
  # (seulement Londres et Casablanca, avec heure d'été)
  adb shell setprop persist.sys.timezone Africa/Abidjan >/dev/null 2>&1 || true
  TZ_NOW=$(adb shell getprop persist.sys.timezone | tr -d '\r')
fi
if [ "$TZ_NOW" = "Africa/Abidjan" ]; then
  ok "Africa/Abidjan (heure $(adb shell date +%H:%M | tr -d '\r'))"
else
  # Sinon, à la main depuis l'écran Date et heure
  warn "Fuseau « $TZ_NOW » : régler « Abidjan » sur le terminal (écran Date et heure ouvert)"
  adb shell am start -a android.settings.DATE_SETTINGS >/dev/null
  read -r -p "  Entrée quand c'est fait… " _
  TZ_NOW=$(adb shell getprop persist.sys.timezone | tr -d '\r')
  [ "$TZ_NOW" = "Africa/Abidjan" ] && ok "Africa/Abidjan" || warn "Fuseau toujours « $TZ_NOW »"
fi

# --- 3. Chrome ---------------------------------------------------------------------------------
step "3. Chrome (la caisse a besoin de Chrome 111 ou plus)"
chrome_version() { adb shell dumpsys package com.android.chrome | grep -m1 versionName | sed 's/.*=//' | tr -d '\r'; }
CHROME_NOW=$(chrome_version)
if [ "${CHROME_NOW%%.*}" -ge "$CHROME_MIN" ] 2>/dev/null; then
  ok "Chrome $CHROME_NOW"
else
  [ -n "$CHROME_APK" ] || die "Chrome $CHROME_NOW : relancer avec --chrome <APK Chrome 119 arm64 Android 7.0+>"
  [ -x "$APKSIGNER" ] || die "apksigner introuvable ($APKSIGNER)"
  CERT=$("$APKSIGNER" verify --print-certs "$CHROME_APK" 2>/dev/null | grep -m1 'SHA-256 digest' | awk '{print $NF}')
  [ "$CERT" = "$CHROME_CERT" ] || die "L'APK n'est pas signé par Google (certificat ${CERT:-illisible}) : ne pas l'installer"
  ok "APK signé par Google"
  adb install -r "$CHROME_APK" | tail -1
  CHROME_NOW=$(chrome_version)
  [ "${CHROME_NOW%%.*}" -ge "$CHROME_MIN" ] || die "Chrome toujours en $CHROME_NOW"
  ok "Chrome $CHROME_NOW installé"
fi

if ask "Ouvrir l'espace salle dans Chrome sur le terminal ?"; then
  adb shell am start -a android.intent.action.VIEW -d "$API_URL/salle" com.android.chrome >/dev/null
  ok "Ouvert : terminer à la main (« Utiliser l'appli sans compte », ⋮ → Ajouter à l'écran d'accueil)"
fi

# --- 4. Agent d'impression ---------------------------------------------------------------------
step "4. Agent d'impression"
[ -f "$AGENT_APK" ] || die "APK introuvable : $AGENT_APK (./gradlew assembleRelease, ou --apk)"
adb install -r "$AGENT_APK" | tail -1
ok "$(adb shell dumpsys package $PKG | grep -m1 versionName | tr -d '\r ' )"
# Android 7 endort les applis écran éteint (Doze) : l'agent doit pouvoir interroger la caisse
adb shell dumpsys deviceidle whitelist +$PKG >/dev/null
adb shell dumpsys deviceidle whitelist | grep -q "$PKG" && ok "Exempté de l'économie de batterie" \
  || warn "Exemption de batterie non prise : Paramètres → Batterie → Optimisation → Ne pas optimiser"

# --- 5. Configuration de l'agent ---------------------------------------------------------------
step "5. Adresse de la caisse et jeton du terminal"
adb shell input keyevent KEYCODE_WAKEUP
adb shell am force-stop $PKG
adb shell am start -n $PKG/.MainActivity >/dev/null
sleep 2
# Adresse : on vide le champ puis on la saisit
ui_tap 'class="android.widget.EditText"' 1 || die "Écran de l'agent introuvable"
adb shell input keyevent KEYCODE_MOVE_END
adb shell input keyevent $(printf 'KEYCODE_DEL %.0s' $(seq 1 80))
adb shell input text "$API_URL"
# Jeton : champ masqué, il n'apparaît ni à l'écran ni dans le relevé de l'écran
ui_tap 'class="android.widget.EditText"' 2 || die "Champ du jeton introuvable"
adb shell input text "$TOKEN"
unset TOKEN
adb shell input keyevent KEYCODE_BACK # ferme le clavier
sleep 1
scroll_down
ui_tap 'text="ENREGISTRER ET DÉMARRER"' || die "Bouton « Enregistrer et démarrer » introuvable"
ok "Agent configuré sur $API_URL et démarré"

# --- 6. Vérification ---------------------------------------------------------------------------
step "6. Vérification"
STATE=""
for _ in $(seq 1 10); do
  sleep 2
  STATE=$(ui_dump | grep -o 'text="État : [^&"]*' | head -1 | sed 's/text="État : //')
  case "$STATE" in "En ligne"*|"Jeton"*|"À configurer"*) break ;; esac
done
case "$STATE" in
  "En ligne, en attente de bons") ok "Agent en ligne, imprimante prête" ;;
  "En ligne"*) warn "Agent en ligne, mais : ${STATE#En ligne - }" ;;
  *) warn "État de l'agent : ${STATE:-inconnu} (jeton, adresse ou réseau à vérifier)" ;;
esac

if ask "Imprimer un ticket de test ?"; then
  scroll_down
  ui_tap 'text="TICKET DE TEST"' && ok "Ticket de test demandé : il doit sortir sur le terminal" \
    || warn "Bouton « Ticket de test » introuvable"
fi

cat <<'EOF'

À faire à la main sur le terminal :
  - Chrome : « Utiliser l'appli sans compte », ouvrir l'espace salle, ⋮ → Ajouter à l'écran d'accueil
  - Administration : le terminal doit être « Prêt » (onglet Terminaux d'impression)
  - Un envoi en cuisine depuis ce terminal doit sortir ici ; agent arrêté, il sort au comptoir
EOF

if ask "Désactiver le débogage USB maintenant (fin de l'installation) ?"; then
  adb shell settings put global adb_enabled 0 || true
  ok "Débogage USB désactivé"
fi
