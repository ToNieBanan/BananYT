package pl.toniebanan.bananyt;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.StatusBarManager;
import android.content.ComponentName;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.drawable.Icon;
import android.media.projection.MediaProjectionManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.Editable;
import android.text.TextWatcher;
import android.util.DisplayMetrics;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.TextView;
import android.widget.Toast;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.util.Locale;
import java.util.concurrent.Executors;

/** Główny ekran BananYT — proste GUI jak w wersji exe. */
public class MainActivity extends Activity implements TextWatcher {

    static final String EXTRA_AUTOSTART = "autostart";

    private static final int REQUEST_PROJECTION = 100;
    private static final int REQUEST_MIC = 101;
    private static final int REQUEST_NOTIFICATIONS = 102;
    private static final int REQUEST_IMAGE = 103;
    private static final int MAX_VIDEO_EDGE = 1920;

    private Settings settings;
    private TextView timerText;
    private TextView statusText;
    private Button startButton;
    private Button stopButton;
    private Button pauseButton;
    private Button resumeButton;
    private CheckBox micCheck;
    private boolean pendingStart;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private Runnable ticker;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        ticker = () -> {
            refreshUi();
            handler.postDelayed(ticker, 250);
        };
        setContentView(R.layout.activity_main);
        settings = new Settings(this);

        timerText = findViewById(R.id.timerText);
        statusText = findViewById(R.id.statusText);
        startButton = findViewById(R.id.startButton);
        stopButton = findViewById(R.id.stopButton);
        pauseButton = findViewById(R.id.pauseButton);
        resumeButton = findViewById(R.id.resumeButton);
        micCheck = findViewById(R.id.micCheck);
        CheckBox outroCheck = findViewById(R.id.outroCheck);
        EditText nickInput = findViewById(R.id.nickInput);

        micCheck.setChecked(settings.microphone());
        outroCheck.setChecked(settings.outroEnabled());
        nickInput.setText(settings.nick());
        refreshChannelPreview();

        micCheck.setOnCheckedChangeListener((v, checked) -> settings.setMicrophone(checked));
        outroCheck.setOnCheckedChangeListener((v, checked) -> settings.setOutroEnabled(checked));
        nickInput.addTextChangedListener(this);

        int[] checkIds = {R.id.subCheck, R.id.likeCheck, R.id.bellCheck,
                R.id.commentCheck, R.id.shareCheck};
        for (int i = 0; i < checkIds.length; i++) {
            CheckBox check = findViewById(checkIds[i]);
            String key = Settings.ELEMENT_KEYS[i];
            check.setChecked(settings.element(key));
            check.setOnCheckedChangeListener((v, checked) -> settings.setElement(key, checked));
        }

        startButton.setOnClickListener(v -> startFlow());
        stopButton.setOnClickListener(v ->
                RecorderService.sendAction(this, RecorderService.ACTION_STOP));
        pauseButton.setOnClickListener(v ->
                RecorderService.sendAction(this, RecorderService.ACTION_PAUSE));
        resumeButton.setOnClickListener(v ->
                RecorderService.sendAction(this, RecorderService.ACTION_RESUME));
        findViewById(R.id.pickImageButton).setOnClickListener(v -> pickChannelImage());
        findViewById(R.id.addTileButton).setOnClickListener(v -> addTile());

        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS},
                    REQUEST_NOTIFICATIONS);
        }

        handleAutostart(getIntent());
    }

    // Nick zapisuje się od razu przy pisaniu.
    @Override
    public void beforeTextChanged(CharSequence s, int start, int count, int after) {
    }

    @Override
    public void onTextChanged(CharSequence s, int start, int before, int count) {
        settings.setNick(s.toString());
    }

    @Override
    public void afterTextChanged(Editable s) {
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleAutostart(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        RecorderService.setListener(() -> runOnUiThread(this::refreshUi));
        handler.post(ticker);
        refreshUi();
    }

    @Override
    protected void onPause() {
        super.onPause();
        handler.removeCallbacks(ticker);
    }

    private void handleAutostart(Intent intent) {
        if (intent != null && intent.getBooleanExtra(EXTRA_AUTOSTART, false)
                && RecorderService.state == RecorderService.STATE_IDLE) {
            intent.removeExtra(EXTRA_AUTOSTART);
            handler.postDelayed(this::startFlow, 350);
        }
    }

    // ------------------------------------------------------------- nagrywanie

    private void startFlow() {
        if (RecorderService.isBusy()) {
            return;
        }
        if (micCheck.isChecked()
                && checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                != PackageManager.PERMISSION_GRANTED) {
            pendingStart = true;
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQUEST_MIC);
            return;
        }
        requestProjection();
    }

    private void requestProjection() {
        MediaProjectionManager manager =
                (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
        startActivityForResult(manager.createScreenCaptureIntent(), REQUEST_PROJECTION);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQUEST_MIC && pendingStart) {
            pendingStart = false;
            if (grantResults.length == 0
                    || grantResults[0] != PackageManager.PERMISSION_GRANTED) {
                Toast.makeText(this,
                        "Bez mikrofonu — film zapisze się bez głosu",
                        Toast.LENGTH_LONG).show();
            }
            requestProjection();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQUEST_PROJECTION) {
            if (resultCode != RESULT_OK || data == null) {
                Toast.makeText(this, "Anulowano nagrywanie", Toast.LENGTH_SHORT).show();
                return;
            }
            boolean useMic = micCheck.isChecked()
                    && checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                    == PackageManager.PERMISSION_GRANTED;
            int[] size = videoSize();
            Intent service = new Intent(this, RecorderService.class)
                    .setAction(RecorderService.ACTION_START)
                    .putExtra(RecorderService.EXTRA_RESULT_CODE, resultCode)
                    .putExtra(RecorderService.EXTRA_DATA, data)
                    .putExtra(RecorderService.EXTRA_USE_MIC, useMic)
                    .putExtra(RecorderService.EXTRA_WIDTH, size[0])
                    .putExtra(RecorderService.EXTRA_HEIGHT, size[1])
                    .putExtra(RecorderService.EXTRA_DPI, size[2]);
            if (Build.VERSION.SDK_INT >= 26) {
                startForegroundService(service);
            } else {
                startService(service);
            }
            // Chowamy aplikację, żeby nie było jej na filmie.
            moveTaskToBack(true);
        } else if (requestCode == REQUEST_IMAGE && resultCode == RESULT_OK && data != null) {
            saveChannelImage(data.getData());
        }
    }

    /** Rozmiar filmu: ekran telefonu, dłuższy bok max 1920, wymiary parzyste. */
    private int[] videoSize() {
        DisplayMetrics metrics = getResources().getDisplayMetrics();
        int width = metrics.widthPixels;
        int height = metrics.heightPixels;
        int longest = Math.max(width, height);
        if (longest > MAX_VIDEO_EDGE) {
            float scale = MAX_VIDEO_EDGE / (float) longest;
            width = Math.round(width * scale);
            height = Math.round(height * scale);
        }
        width -= width % 2;
        height -= height % 2;
        return new int[]{width, height, metrics.densityDpi};
    }

    // ---------------------------------------------------------- grafika kanału

    private void pickChannelImage() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT)
                .addCategory(Intent.CATEGORY_OPENABLE)
                .setType("image/*");
        startActivityForResult(intent, REQUEST_IMAGE);
    }

    private void saveChannelImage(Uri uri) {
        if (uri == null) {
            return;
        }
        new Thread(() -> {
            try (InputStream in = getContentResolver().openInputStream(uri)) {
                Bitmap bitmap = BitmapFactory.decodeStream(in);
                if (bitmap == null) {
                    throw new IllegalStateException("To nie jest grafika");
                }
                int longest = Math.max(bitmap.getWidth(), bitmap.getHeight());
                if (longest > 1024) {
                    float scale = 1024f / longest;
                    bitmap = Bitmap.createScaledBitmap(bitmap,
                            Math.round(bitmap.getWidth() * scale),
                            Math.round(bitmap.getHeight() * scale), true);
                }
                File file = Settings.channelImageFile(this);
                try (FileOutputStream out = new FileOutputStream(file)) {
                    bitmap.compress(Bitmap.CompressFormat.PNG, 100, out);
                }
                settings.setHasChannelImage(true);
                runOnUiThread(() -> {
                    refreshChannelPreview();
                    Toast.makeText(this, "Grafika kanału ustawiona ✅",
                            Toast.LENGTH_SHORT).show();
                });
            } catch (Exception e) {
                runOnUiThread(() -> Toast.makeText(this,
                        "Nie udało się wczytać grafiki", Toast.LENGTH_LONG).show());
            }
        }, "bananyt-image").start();
    }

    private void refreshChannelPreview() {
        ImageView preview = findViewById(R.id.channelPreview);
        TextView label = findViewById(R.id.channelLabel);
        Bitmap bitmap = settings.channelBitmap(this);
        if (bitmap != null) {
            preview.setImageBitmap(bitmap);
        }
        label.setText(settings.hasChannelImage()
                ? "Grafika kanału: Twoja grafika ✅"
                : "Grafika kanału: domyślny banan");
    }

    // ---------------------------------------------------------------- kafelek

    private void addTile() {
        if (Build.VERSION.SDK_INT >= 33) {
            StatusBarManager manager = getSystemService(StatusBarManager.class);
            manager.requestAddTileService(
                    new ComponentName(this, BananTileService.class),
                    "BananYT",
                    Icon.createWithResource(this, R.drawable.ic_tile),
                    Executors.newSingleThreadExecutor(),
                    result -> runOnUiThread(() -> {
                        if (result == StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_ADDED) {
                            Toast.makeText(this,
                                    "Kafelek BananYT dodany u góry ekranu ✅",
                                    Toast.LENGTH_LONG).show();
                        } else if (result
                                == StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_ALREADY_ADDED) {
                            Toast.makeText(this,
                                    "Kafelek BananYT już tam jest ✅",
                                    Toast.LENGTH_LONG).show();
                        } else {
                            showTileInstructions();
                        }
                    }));
        } else {
            showTileInstructions();
        }
    }

    private void showTileInstructions() {
        new AlertDialog.Builder(this)
                .setTitle("Dodaj kafelek BananYT ⚡")
                .setMessage("1. Przeciągnij palcem z góry ekranu w dół, jeszcze raz w dół, "
                        + "żeby rozwinąć szybkie ustawienia (Wi-Fi, Bluetooth).\n\n"
                        + "2. Kliknij ołówek ✏️ albo „Edytuj przyciski”.\n\n"
                        + "3. Znajdź kafelek BananYT i przeciągnij go do przycisków u góry.\n\n"
                        + "Potem jedno kliknięcie kafelka = start nagrywania, "
                        + "drugie = stop.")
                .setPositiveButton("Rozumiem", null)
                .show();
    }

    // -------------------------------------------------------------------- GUI

    private void refreshUi() {
        int state = RecorderService.state;
        startButton.setEnabled(state == RecorderService.STATE_IDLE);
        stopButton.setEnabled(state == RecorderService.STATE_RECORDING
                || state == RecorderService.STATE_PAUSED);
        pauseButton.setEnabled(state == RecorderService.STATE_RECORDING);
        resumeButton.setEnabled(state == RecorderService.STATE_PAUSED);
        statusText.setText(RecorderService.statusMessage);
        long elapsed = RecorderService.elapsedMs() / 1000;
        timerText.setText(String.format(Locale.US, "%02d:%02d",
                elapsed / 60, elapsed % 60));
    }
}
