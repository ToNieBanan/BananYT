package pl.toniebanan.bananyt;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.ComponentName;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.graphics.Bitmap;
import android.hardware.display.DisplayManager;
import android.hardware.display.VirtualDisplay;
import android.media.MediaRecorder;
import android.media.MediaScannerConnection;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.MediaStore;
import android.service.quicksettings.TileService;
import android.util.DisplayMetrics;
import android.widget.Toast;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.FileWriter;
import java.io.InputStream;
import java.io.OutputStream;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * Nagrywanie ekranu (MediaProjection + MediaRecorder) w usłudze
 * pierwszoplanowej. Po stopie dokleja outro i zapisuje film do galerii.
 */
public class RecorderService extends Service {

    static final String ACTION_START = "pl.toniebanan.bananyt.START";
    static final String ACTION_PAUSE = "pl.toniebanan.bananyt.PAUSE";
    static final String ACTION_RESUME = "pl.toniebanan.bananyt.RESUME";
    static final String ACTION_STOP = "pl.toniebanan.bananyt.STOP";

    static final String EXTRA_RESULT_CODE = "result_code";
    static final String EXTRA_DATA = "data";
    static final String EXTRA_USE_MIC = "use_mic";
    static final String EXTRA_WIDTH = "width";
    static final String EXTRA_HEIGHT = "height";
    static final String EXTRA_DPI = "dpi";

    static final int STATE_IDLE = 0;
    static final int STATE_RECORDING = 1;
    static final int STATE_PAUSED = 2;
    static final int STATE_FINISHING = 3;

    private static final String CHANNEL_ID = "bananyt_nagrywanie";
    private static final int NOTIFICATION_ID = 1;
    private static final int DONE_NOTIFICATION_ID = 2;

    static volatile int state = STATE_IDLE;
    static volatile String statusMessage = "Gotowy do nagrywania";
    private static volatile long startedAtElapsed;
    private static volatile long pausedAccumMs;
    private static volatile long pauseStartedElapsed;

    interface Listener {
        void onStateChanged();
    }

    private static volatile Listener listener;

    static void setListener(Listener newListener) {
        listener = newListener;
    }

    static boolean isBusy() {
        return state == STATE_RECORDING || state == STATE_PAUSED
                || state == STATE_FINISHING;
    }

    static long elapsedMs() {
        if (state == STATE_IDLE || state == STATE_FINISHING) {
            return 0;
        }
        long end = state == STATE_PAUSED ? pauseStartedElapsed : SystemClock.elapsedRealtime();
        return Math.max(0, end - startedAtElapsed - pausedAccumMs);
    }

    /** Systemowy przycisk stop nagrywania też kończy film z outro. */
    private static final class ProjectionCallback extends MediaProjection.Callback {
        private final java.lang.ref.WeakReference<RecorderService> serviceRef;

        ProjectionCallback(RecorderService service) {
            serviceRef = new java.lang.ref.WeakReference<>(service);
        }

        @Override
        public void onStop() {
            RecorderService service = serviceRef.get();
            if (service != null
                    && (state == STATE_RECORDING || state == STATE_PAUSED)) {
                service.stopRecording();
            }
        }
    }

    private MediaProjection projection;
    private VirtualDisplay virtualDisplay;
    private MediaRecorder recorder;
    private File tempRecording;
    private int videoWidth;
    private int videoHeight;
    private int videoBitRate;
    private boolean hasAudio;

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null || intent.getAction() == null) {
            return START_NOT_STICKY;
        }
        switch (intent.getAction()) {
            case ACTION_START:
                if (state == STATE_IDLE) {
                    startRecording(intent);
                }
                break;
            case ACTION_PAUSE:
                pauseRecording();
                break;
            case ACTION_RESUME:
                resumeRecording();
                break;
            case ACTION_STOP:
                if (state == STATE_RECORDING || state == STATE_PAUSED) {
                    stopRecording();
                }
                break;
            default:
                break;
        }
        return START_NOT_STICKY;
    }

    // ------------------------------------------------------------ nagrywanie

    private void startRecording(Intent intent) {
        int resultCode = intent.getIntExtra(EXTRA_RESULT_CODE, 0);
        Intent data;
        if (Build.VERSION.SDK_INT >= 33) {
            data = intent.getParcelableExtra(EXTRA_DATA, Intent.class);
        } else {
            data = intent.getParcelableExtra(EXTRA_DATA);
        }
        boolean useMic = intent.getBooleanExtra(EXTRA_USE_MIC, false);
        DisplayMetrics metrics = getResources().getDisplayMetrics();
        videoWidth = intent.getIntExtra(EXTRA_WIDTH, metrics.widthPixels);
        videoHeight = intent.getIntExtra(EXTRA_HEIGHT, metrics.heightPixels);
        int dpi = intent.getIntExtra(EXTRA_DPI, metrics.densityDpi);
        videoBitRate = (int) Math.max(4_000_000,
                Math.min(16_000_000, (long) videoWidth * videoHeight * 30 * 0.12));

        try {
            MediaProjectionManager manager =
                    (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
            projection = manager.getMediaProjection(resultCode, data);
            if (projection == null) {
                throw new IllegalStateException("Brak zgody na nagrywanie ekranu");
            }
            projection.registerCallback(new ProjectionCallback(this),
                    new Handler(Looper.getMainLooper()));

            // Android 14: usługa pierwszoplanowa musi ruszyć przed VirtualDisplay.
            startForegroundWithType(buildNotification("Nagrywanie trwa 🔴"));

            tempRecording = new File(getCacheDir(), "nagranie-tmp.mp4");
            try {
                setupRecorderAndDisplay(useMic, dpi);
                hasAudio = useMic;
            } catch (Exception micError) {
                if (!useMic) {
                    throw micError;
                }
                // Mikrofon niedostępny — nagrywamy sam obraz, jak w exe.
                log("Mikrofon niedostępny, nagrywam bez dźwięku: " + micError);
                releaseRecorderAndDisplay();
                setupRecorderAndDisplay(false, dpi);
                hasAudio = false;
            }
            recorder.start();

            state = STATE_RECORDING;
            startedAtElapsed = SystemClock.elapsedRealtime();
            pausedAccumMs = 0;
            statusMessage = "Nagrywanie trwa 🔴";
            updateNotification();
            notifyChanged();
        } catch (Exception e) {
            log("Start nagrywania nieudany: " + e);
            statusMessage = "Nie udało się zacząć nagrywania: " + e.getMessage();
            Toast.makeText(this, statusMessage, Toast.LENGTH_LONG).show();
            cleanupCapture();
            state = STATE_IDLE;
            notifyChanged();
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
        }
    }

    private void setupRecorderAndDisplay(boolean useMic, int dpi) throws Exception {
        recorder = Build.VERSION.SDK_INT >= 31 ? new MediaRecorder(this) : new MediaRecorder();
        if (useMic) {
            recorder.setAudioSource(MediaRecorder.AudioSource.MIC);
        }
        recorder.setVideoSource(MediaRecorder.VideoSource.SURFACE);
        recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
        recorder.setOutputFile(tempRecording.getAbsolutePath());
        recorder.setVideoSize(videoWidth, videoHeight);
        recorder.setVideoFrameRate(OutroMaker.FPS);
        recorder.setVideoEncodingBitRate(videoBitRate);
        recorder.setVideoEncoder(MediaRecorder.VideoEncoder.H264);
        if (useMic) {
            recorder.setAudioEncoder(MediaRecorder.AudioEncoder.AAC);
            recorder.setAudioSamplingRate(44100);
            recorder.setAudioChannels(1);
            recorder.setAudioEncodingBitRate(128000);
        }
        recorder.prepare();
        virtualDisplay = projection.createVirtualDisplay(
                "BananYT", videoWidth, videoHeight, dpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR,
                recorder.getSurface(), null, null);
        if (virtualDisplay == null) {
            throw new IllegalStateException("Nie udało się utworzyć ekranu nagrywania");
        }
    }

    private void pauseRecording() {
        if (state != STATE_RECORDING || recorder == null) {
            return;
        }
        try {
            recorder.pause();
            state = STATE_PAUSED;
            pauseStartedElapsed = SystemClock.elapsedRealtime();
            statusMessage = "Pauza ⏸";
        } catch (Exception e) {
            statusMessage = "Nie udało się zapauzować (za wcześnie?)";
        }
        updateNotification();
        notifyChanged();
    }

    private void resumeRecording() {
        if (state != STATE_PAUSED || recorder == null) {
            return;
        }
        try {
            recorder.resume();
            pausedAccumMs += SystemClock.elapsedRealtime() - pauseStartedElapsed;
            state = STATE_RECORDING;
            statusMessage = "Nagrywanie trwa 🔴";
        } catch (Exception e) {
            statusMessage = "Nie udało się wznowić nagrywania";
        }
        updateNotification();
        notifyChanged();
    }

    private void stopRecording() {
        state = STATE_FINISHING;
        statusMessage = "Doklejam outro… ✨";
        updateNotification();
        notifyChanged();
        new Thread(this::finishRecording, "bananyt-finish").start();
    }

    /** Stop + outro + zapis do galerii, w wątku roboczym. */
    private void finishRecording() {
        boolean recorded = false;
        try {
            if (recorder != null) {
                recorder.stop();
                recorded = tempRecording != null && tempRecording.length() > 0;
            }
        } catch (Exception e) {
            log("Stop nagrywania: " + e);
        }
        cleanupCapture();

        if (!recorded) {
            statusMessage = "Nagranie było za krótkie, nic nie zapisano";
            finishService();
            return;
        }

        Settings settings = new Settings(this);
        File finalFile = tempRecording;
        boolean outroOk = false;
        if (settings.outroEnabled()) {
            File outroFile = new File(getCacheDir(), "outro-tmp.mp4");
            File joinedFile = new File(getCacheDir(), "final-tmp.mp4");
            try {
                boolean[] elements = new boolean[Settings.ELEMENT_KEYS.length];
                for (int i = 0; i < elements.length; i++) {
                    elements[i] = settings.element(Settings.ELEMENT_KEYS[i]);
                }
                Bitmap channelImage = settings.channelBitmap(this);
                OutroMaker.makeOutro(outroFile, videoWidth, videoHeight, videoBitRate,
                        hasAudio, settings.nick(), channelImage, elements);
                OutroMaker.concat(tempRecording, outroFile, joinedFile);
                finalFile = joinedFile;
                outroOk = true;
            } catch (Exception e) {
                // Jak outro się nie uda, zapisujemy samo nagranie.
                log("Outro nieudane, zapisuję samo nagranie: " + e);
                finalFile = tempRecording;
            } finally {
                //noinspection ResultOfMethodCallIgnored
                outroFile.delete();
            }
        }

        String name = "BananYT_"
                + new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date())
                + ".mp4";
        try {
            saveToGallery(finalFile, name);
            statusMessage = outroOk
                    ? "Gotowe! Film z outro zapisany: " + name + " 🎉"
                    : "Gotowe! Film zapisany: " + name + " 🎉";
            showDoneNotification(name);
        } catch (Exception e) {
            log("Zapis filmu nieudany: " + e);
            statusMessage = "Nie udało się zapisać filmu: " + e.getMessage();
        } finally {
            if (finalFile != tempRecording) {
                //noinspection ResultOfMethodCallIgnored
                finalFile.delete();
            }
            //noinspection ResultOfMethodCallIgnored
            tempRecording.delete();
        }
        finishService();
    }

    private void finishService() {
        state = STATE_IDLE;
        notifyChanged();
        new Handler(Looper.getMainLooper()).post(() -> {
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
        });
    }

    private void saveToGallery(File source, String name) throws Exception {
        if (Build.VERSION.SDK_INT >= 29) {
            ContentResolver resolver = getContentResolver();
            ContentValues values = new ContentValues();
            values.put(MediaStore.Video.Media.DISPLAY_NAME, name);
            values.put(MediaStore.Video.Media.MIME_TYPE, "video/mp4");
            values.put(MediaStore.Video.Media.RELATIVE_PATH,
                    Environment.DIRECTORY_MOVIES + "/BananYT");
            values.put(MediaStore.Video.Media.IS_PENDING, 1);
            Uri uri = resolver.insert(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, values);
            if (uri == null) {
                throw new IllegalStateException("Galeria odrzuciła film");
            }
            try (InputStream in = new FileInputStream(source);
                 OutputStream out = resolver.openOutputStream(uri)) {
                if (out == null) {
                    throw new IllegalStateException("Nie można zapisać w galerii");
                }
                copy(in, out);
            }
            values.clear();
            values.put(MediaStore.Video.Media.IS_PENDING, 0);
            resolver.update(uri, values, null, null);
        } else {
            File dir = new File(getExternalFilesDir(Environment.DIRECTORY_MOVIES), "BananYT");
            if (!dir.exists() && !dir.mkdirs()) {
                throw new IllegalStateException("Nie można utworzyć folderu filmu");
            }
            File dest = new File(dir, name);
            try (InputStream in = new FileInputStream(source);
                 OutputStream out = new FileOutputStream(dest)) {
                copy(in, out);
            }
            MediaScannerConnection.scanFile(this,
                    new String[]{dest.getAbsolutePath()},
                    new String[]{"video/mp4"}, null);
        }
    }

    private static void copy(InputStream in, OutputStream out) throws Exception {
        byte[] buffer = new byte[64 * 1024];
        int read;
        while ((read = in.read(buffer)) > 0) {
            out.write(buffer, 0, read);
        }
    }

    private void releaseRecorderAndDisplay() {
        if (virtualDisplay != null) {
            virtualDisplay.release();
            virtualDisplay = null;
        }
        if (recorder != null) {
            try {
                recorder.reset();
            } catch (Exception ignored) {
            }
            recorder.release();
            recorder = null;
        }
    }

    private void cleanupCapture() {
        releaseRecorderAndDisplay();
        if (projection != null) {
            try {
                projection.stop();
            } catch (Exception ignored) {
            }
            projection = null;
        }
    }

    // ----------------------------------------------------------- powiadomienia

    private void startForegroundWithType(Notification notification) {
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTIFICATION_ID, notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION);
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }

    private Notification buildNotification(String text) {
        NotificationManager manager =
                (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager.getNotificationChannel(CHANNEL_ID) == null) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID, "Nagrywanie BananYT", NotificationManager.IMPORTANCE_LOW);
            channel.setDescription("Nagrywanie ekranu i doklejanie outro");
            manager.createNotificationChannel(channel);
        }
        Intent openApp = new Intent(this, MainActivity.class);
        PendingIntent contentIntent = PendingIntent.getActivity(this, 0, openApp,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder = new Notification.Builder(this, CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_tile)
                .setContentTitle("BananYT")
                .setContentText(text)
                .setContentIntent(contentIntent)
                .setOngoing(true)
                .setOnlyAlertOnce(true);
        if (state == STATE_RECORDING) {
            builder.addAction(actionButton("⏸ Pauza", ACTION_PAUSE, 1));
        } else if (state == STATE_PAUSED) {
            builder.addAction(actionButton("▶ Wznów", ACTION_RESUME, 2));
        }
        if (state == STATE_RECORDING || state == STATE_PAUSED) {
            builder.addAction(actionButton("■ STOP", ACTION_STOP, 3));
        }
        return builder.build();
    }

    private Notification.Action actionButton(String label, String action, int requestCode) {
        Intent intent = new Intent(this, RecorderService.class).setAction(action);
        PendingIntent pending = PendingIntent.getService(this, requestCode, intent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Action.Builder(
                android.R.drawable.ic_media_pause, label, pending).build();
    }

    private void updateNotification() {
        NotificationManager manager =
                (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        manager.notify(NOTIFICATION_ID, buildNotification(statusMessage));
    }

    private void showDoneNotification(String name) {
        NotificationManager manager =
                (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        Intent openApp = new Intent(this, MainActivity.class);
        PendingIntent contentIntent = PendingIntent.getActivity(this, 10, openApp,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification notification = new Notification.Builder(this, CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_tile)
                .setContentTitle("BananYT — film gotowy 🎉")
                .setContentText(name + " • Filmy/BananYT")
                .setContentIntent(contentIntent)
                .setAutoCancel(true)
                .build();
        manager.notify(DONE_NOTIFICATION_ID, notification);
    }

    private void notifyChanged() {
        Listener current = listener;
        if (current != null) {
            current.onStateChanged();
        }
        try {
            TileService.requestListeningState(this,
                    new ComponentName(this, BananTileService.class));
        } catch (Exception ignored) {
        }
    }

    private void log(String message) {
        try (FileWriter writer = new FileWriter(
                new File(getFilesDir(), "bananyt-log.txt"), true)) {
            writer.write(new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US)
                    .format(new Date()) + " " + message + "\n");
        } catch (Exception ignored) {
        }
    }

    static void sendAction(Context context, String action) {
        Intent intent = new Intent(context, RecorderService.class).setAction(action);
        context.startService(intent);
    }
}
