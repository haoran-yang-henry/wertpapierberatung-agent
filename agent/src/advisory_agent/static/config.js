/* Laufzeit-Konfiguration der Oberfläche.
 *
 * apiBase: Basis-URL des Agent Service. Leer = gleicher Ursprung – so liefert der Agent Service lokal und auf Cloud Run
 * Oberfläche und API gemeinsam aus. Für GitHub Pages ersetzt scripts/build-pages.sh diese Datei durch eine mit der
 * Cloud-Run-URL (docs/deployment.md).
 */
window.ADVISORY_CONFIG = { apiBase: "" };
