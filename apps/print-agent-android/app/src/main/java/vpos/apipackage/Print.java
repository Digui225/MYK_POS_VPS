package vpos.apipackage;

/**
 * Imprimante intégrée du terminal Ciontek (SDK « vpos », libPosApi-C.so).
 * Le nom du paquet et des méthodes doit rester identique : la bibliothèque du fabricant
 * expose ses fonctions JNI sous ces noms exacts. Codes retour : 0 = succès.
 */
public final class Print {
    static {
        System.loadLibrary("PosApi-C");
    }

    private Print() {}

    /** Vide le tampon d'impression. */
    public static native int Lib_PrnInit();

    /** Police : hauteur, largeur (points) et zoom. */
    public static native int Lib_PrnSetFont(byte fontHeight, byte fontWidth, byte fontZoom);

    public static native int Lib_PrnSetAlign(int align);

    public static native int Lib_PrnSetGray(int gray);

    public static native int Lib_PrnSetLineSpace(int space);

    /** Ajoute du texte au tampon, encodé en UTF-16 big-endian (comme le SDK du fabricant). */
    public static native int Lib_PrnStr(byte[] text);

    /**
     * Ajoute une image au tampon : largeur et hauteur sur 2 octets chacune, un octet à 0,
     * puis 1 bit par point (poids fort à gauche, 1 = noir).
     */
    public static native int Lib_PrnLogo(byte[] dots);

    /** Avance le papier de n pas. */
    public static native int Lib_PrnStep(int step);

    /** Imprime le tampon. */
    public static native int Lib_PrnStart();

    public static native int Lib_PrnCheckStatus();

    /** 1 si le terminal est en charge (à donner avant chaque vérification d'état). */
    public static native int Lib_PrnIsCharge(int charging);

    /** Tension de la batterie, en centièmes de volt x 2 (batt_vol en mV x 2 / 100). */
    public static native int Lib_PrnSetVoltage(int voltage);

    public static native int Lib_PrnClose();
}
