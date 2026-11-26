package vpos.apipackage;

/** Fonctions système du SDK Ciontek utilisées par l'agent (même contrainte de nom que Print). */
public final class Sys {
    static {
        System.loadLibrary("PosApi-C");
    }

    private Sys() {}

    /**
     * Alimentation du module des périphériques (dont l'imprimante) : 1 = allumé. Après un
     * redémarrage du terminal, il reste éteint tant qu'aucune appli ne l'allume, et l'imprimante
     * répond -1002 ; l'appli de démonstration du fabricant l'appelle au démarrage.
     */
    public static native int Lib_Setpower(int on);
}
