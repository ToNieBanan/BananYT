package pl.toniebanan.bananyt;

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;

import java.io.File;

/** Ustawienia BananYT — takie same jak w wersji exe. */
final class Settings {

    static final String[] ELEMENT_KEYS = {"sub", "like", "bell", "comment", "share"};
    static final String[] ELEMENT_LABELS = {
            "Subskrybuj", "Like", "Dzwoneczek", "Komentarz", "Udostępnij"};

    private final SharedPreferences prefs;

    Settings(Context context) {
        prefs = context.getSharedPreferences("bananyt", Context.MODE_PRIVATE);
    }

    boolean microphone() {
        return prefs.getBoolean("microphone", true);
    }

    void setMicrophone(boolean value) {
        prefs.edit().putBoolean("microphone", value).apply();
    }

    boolean outroEnabled() {
        return prefs.getBoolean("outro_enabled", true);
    }

    void setOutroEnabled(boolean value) {
        prefs.edit().putBoolean("outro_enabled", value).apply();
    }

    String nick() {
        return prefs.getString("nick", "");
    }

    void setNick(String value) {
        prefs.edit().putString("nick", value == null ? "" : value).apply();
    }

    boolean element(String key) {
        boolean def = key.equals("sub") || key.equals("like") || key.equals("bell");
        return prefs.getBoolean("outro_" + key, def);
    }

    void setElement(String key, boolean value) {
        prefs.edit().putBoolean("outro_" + key, value).apply();
    }

    boolean hasChannelImage() {
        return prefs.getBoolean("has_channel_image", false);
    }

    void setHasChannelImage(boolean value) {
        prefs.edit().putBoolean("has_channel_image", value).apply();
    }

    static File channelImageFile(Context context) {
        return new File(context.getFilesDir(), "grafika-kanalu.png");
    }

    /** Grafika kanału wybrana przez użytkownika albo domyślny banan. */
    Bitmap channelBitmap(Context context) {
        File file = channelImageFile(context);
        if (hasChannelImage() && file.exists()) {
            Bitmap bmp = BitmapFactory.decodeFile(file.getAbsolutePath());
            if (bmp != null) {
                return bmp;
            }
        }
        return BitmapFactory.decodeResource(context.getResources(), R.mipmap.ic_launcher);
    }
}
