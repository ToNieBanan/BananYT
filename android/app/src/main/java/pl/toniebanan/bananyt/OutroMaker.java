package pl.toniebanan.bananyt;

import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.Typeface;
import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaExtractor;
import android.media.MediaFormat;
import android.media.MediaMetadataRetriever;
import android.media.MediaMuxer;
import android.view.Surface;

import java.io.File;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * Generuje 5-sekundowe animowane outro (takie samo jak w exe) i dokleja je
 * na końcu nagrania, bez ponownego kodowania całego filmu.
 */
final class OutroMaker {

    static final int FPS = 30;
    static final int OUTRO_SECONDS = 5;
    private static final int AUDIO_RATE = 44100;

    private OutroMaker() {
    }

    // ------------------------------------------------------------- outro MP4

    private static final class Sample {
        final int track; // 0 = wideo, 1 = audio
        final byte[] data;
        final long ptsUs;
        final int flags;

        Sample(int track, byte[] data, long ptsUs, int flags) {
            this.track = track;
            this.data = data;
            this.ptsUs = ptsUs;
            this.flags = flags;
        }
    }

    /**
     * Tworzy plik outro o tej samej rozdzielczości co nagranie.
     * Gdy nagranie ma dźwięk, outro dostaje cichą ścieżkę audio,
     * żeby dało się je dokleić bez rozjazdu ścieżek.
     */
    static void makeOutro(File out, int width, int height, int bitRate, boolean withAudio,
                          String nick, Bitmap channelImage, boolean[] elements) throws IOException {
        MediaFormat videoFormat = MediaFormat.createVideoFormat(
                MediaFormat.MIMETYPE_VIDEO_AVC, width, height);
        videoFormat.setInteger(MediaFormat.KEY_COLOR_FORMAT,
                MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface);
        videoFormat.setInteger(MediaFormat.KEY_BIT_RATE, bitRate);
        videoFormat.setInteger(MediaFormat.KEY_FRAME_RATE, FPS);
        videoFormat.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1);

        MediaCodec videoCodec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC);
        try {
            MediaFormat withProfile = new MediaFormat(videoFormat);
            withProfile.setInteger(MediaFormat.KEY_PROFILE,
                    MediaCodecInfo.CodecProfileLevel.AVCProfileHigh);
            withProfile.setInteger(MediaFormat.KEY_LEVEL,
                    MediaCodecInfo.CodecProfileLevel.AVCLevel41);
            videoCodec.configure(withProfile, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
        } catch (Exception e) {
            videoCodec.reset();
            videoCodec.configure(videoFormat, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
        }
        Surface surface = videoCodec.createInputSurface();
        videoCodec.start();

        MediaCodec audioCodec = null;
        if (withAudio) {
            MediaFormat audioFormat = MediaFormat.createAudioFormat(
                    MediaFormat.MIMETYPE_AUDIO_AAC, AUDIO_RATE, 1);
            audioFormat.setInteger(MediaFormat.KEY_AAC_PROFILE,
                    MediaCodecInfo.CodecProfileLevel.AACObjectLC);
            audioFormat.setInteger(MediaFormat.KEY_BIT_RATE, 128000);
            audioFormat.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 16384);
            audioCodec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_AUDIO_AAC);
            audioCodec.configure(audioFormat, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
            audioCodec.start();
        }

        List<Sample> samples = new ArrayList<>();
        MediaFormat[] outFormats = new MediaFormat[2];
        boolean[] eos = new boolean[2];
        int totalFrames = FPS * OUTRO_SECONDS;
        int samplesPerFrame = AUDIO_RATE / FPS;
        byte[] silence = new byte[samplesPerFrame * 2]; // mono 16-bit

        try {
            long startNs = System.nanoTime();
            for (int frame = 0; frame < totalFrames; frame++) {
                double t = frame / (double) FPS;
                Canvas canvas = surface.lockCanvas(null);
                try {
                    drawOutroFrame(canvas, t, width, height, nick, channelImage, elements);
                } finally {
                    surface.unlockCanvasAndPost(canvas);
                }
                if (audioCodec != null) {
                    feedAudio(audioCodec, silence, frame * 1000000L / FPS);
                }
                drain(videoCodec, 0, samples, outFormats, eos);
                if (audioCodec != null) {
                    drain(audioCodec, 1, samples, outFormats, eos);
                }
                // Klatki z powierzchni dostają czas systemowy, więc outro
                // rysujemy w czasie rzeczywistym (5 sekund).
                long targetNs = startNs + (frame + 1) * 1000000000L / FPS;
                long sleepMs = (targetNs - System.nanoTime()) / 1000000L;
                if (sleepMs > 0) {
                    try {
                        Thread.sleep(sleepMs);
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        break;
                    }
                }
            }
            videoCodec.signalEndOfInputStream();
            if (audioCodec != null) {
                feedAudioEos(audioCodec, OUTRO_SECONDS * 1000000L);
            } else {
                eos[1] = true;
            }
            long deadline = System.currentTimeMillis() + 15000;
            while ((!eos[0] || !eos[1]) && System.currentTimeMillis() < deadline) {
                drain(videoCodec, 0, samples, outFormats, eos);
                if (audioCodec != null) {
                    drain(audioCodec, 1, samples, outFormats, eos);
                }
            }
        } finally {
            try {
                videoCodec.stop();
            } catch (Exception ignored) {
            }
            videoCodec.release();
            surface.release();
            if (audioCodec != null) {
                try {
                    audioCodec.stop();
                } catch (Exception ignored) {
                }
                audioCodec.release();
            }
        }

        if (outFormats[0] == null) {
            throw new IOException("Nie udało się zakodować outro");
        }
        // Czasy klatek wideo liczymy od pierwszej klatki.
        long firstPts = Long.MAX_VALUE;
        for (Sample s : samples) {
            if (s.track == 0) {
                firstPts = Math.min(firstPts, s.ptsUs);
            }
        }
        if (firstPts == Long.MAX_VALUE) {
            throw new IOException("Outro nie ma klatek");
        }
        final long firstVideoPts = firstPts;
        Collections.sort(samples, (a, b) -> Long.compare(
                a.track == 0 ? a.ptsUs - firstVideoPts : a.ptsUs,
                b.track == 0 ? b.ptsUs - firstVideoPts : b.ptsUs));

        MediaMuxer muxer = new MediaMuxer(out.getAbsolutePath(),
                MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4);
        try {
            int videoTrack = muxer.addTrack(outFormats[0]);
            int audioTrack = (withAudio && outFormats[1] != null)
                    ? muxer.addTrack(outFormats[1]) : -1;
            muxer.start();
            MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
            for (Sample s : samples) {
                int track = s.track == 0 ? videoTrack : audioTrack;
                if (track < 0) {
                    continue;
                }
                info.set(0, s.data.length,
                        s.track == 0 ? s.ptsUs - firstPts : s.ptsUs, s.flags);
                muxer.writeSampleData(track, ByteBuffer.wrap(s.data), info);
            }
        } finally {
            try {
                muxer.stop();
            } catch (Exception ignored) {
            }
            muxer.release();
        }
    }

    private static void feedAudio(MediaCodec codec, byte[] pcm, long ptsUs) {
        int index = codec.dequeueInputBuffer(10000);
        if (index < 0) {
            return;
        }
        ByteBuffer buffer = codec.getInputBuffer(index);
        if (buffer == null) {
            codec.queueInputBuffer(index, 0, 0, ptsUs, 0);
            return;
        }
        buffer.clear();
        buffer.put(pcm, 0, Math.min(pcm.length, buffer.capacity()));
        codec.queueInputBuffer(index, 0, Math.min(pcm.length, buffer.capacity()), ptsUs, 0);
    }

    private static void feedAudioEos(MediaCodec codec, long ptsUs) {
        int index = codec.dequeueInputBuffer(100000);
        if (index >= 0) {
            codec.queueInputBuffer(index, 0, 0, ptsUs, MediaCodec.BUFFER_FLAG_END_OF_STREAM);
        }
    }

    private static void drain(MediaCodec codec, int track, List<Sample> samples,
                              MediaFormat[] outFormats, boolean[] eos) {
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        while (true) {
            int index = codec.dequeueOutputBuffer(info, 0);
            if (index == MediaCodec.INFO_TRY_AGAIN_LATER) {
                return;
            }
            if (index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                outFormats[track] = codec.getOutputFormat();
                continue;
            }
            if (index < 0) {
                continue;
            }
            ByteBuffer buffer = codec.getOutputBuffer(index);
            if (buffer != null && info.size > 0
                    && (info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) == 0) {
                byte[] data = new byte[info.size];
                buffer.position(info.offset);
                buffer.limit(info.offset + info.size);
                buffer.get(data);
                samples.add(new Sample(track, data, info.presentationTimeUs,
                        info.flags & MediaCodec.BUFFER_FLAG_KEY_FRAME));
            }
            boolean end = (info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0;
            codec.releaseOutputBuffer(index, false);
            if (end) {
                eos[track] = true;
                return;
            }
        }
    }

    // ------------------------------------------------------- doklejanie outro

    /** Łączy nagranie + outro w jeden MP4, kopiując próbki bez przekodowania. */
    static void concat(File recording, File outro, File out) throws IOException {
        MediaExtractor recEx = new MediaExtractor();
        MediaExtractor outEx = new MediaExtractor();
        MediaMuxer muxer = null;
        try {
            recEx.setDataSource(recording.getAbsolutePath());
            outEx.setDataSource(outro.getAbsolutePath());

            int[] recTracks = selectTracks(recEx);
            int[] outTracks = selectTracks(outEx);
            if (recTracks[0] < 0 || outTracks[0] < 0) {
                throw new IOException("Brak ścieżki wideo");
            }
            boolean hasAudio = recTracks[1] >= 0 && outTracks[1] >= 0;

            muxer = new MediaMuxer(out.getAbsolutePath(),
                    MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4);
            int videoTrack = muxer.addTrack(recEx.getTrackFormat(recTracks[0]));
            int audioTrack = hasAudio ? muxer.addTrack(recEx.getTrackFormat(recTracks[1])) : -1;

            int rotation = rotationOf(recording);
            if (rotation == 90 || rotation == 180 || rotation == 270) {
                muxer.setOrientationHint(rotation);
            }
            muxer.start();

            long lastPts = copySamples(recEx, recTracks, muxer, videoTrack, audioTrack, 0);
            long offset = lastPts + 1000000L / FPS;
            copySamples(outEx, outTracks, muxer, videoTrack,
                    hasAudio ? audioTrack : -1, offset);
        } finally {
            recEx.release();
            outEx.release();
            if (muxer != null) {
                try {
                    muxer.stop();
                } catch (Exception ignored) {
                }
                muxer.release();
            }
        }
    }

    /** Zwraca [indeks wideo, indeks audio] albo -1, gdy ścieżki nie ma. */
    private static int[] selectTracks(MediaExtractor extractor) {
        int video = -1;
        int audio = -1;
        for (int i = 0; i < extractor.getTrackCount(); i++) {
            String mime = extractor.getTrackFormat(i).getString(MediaFormat.KEY_MIME);
            if (mime == null) {
                continue;
            }
            if (mime.startsWith("video/") && video < 0) {
                video = i;
            } else if (mime.startsWith("audio/") && audio < 0) {
                audio = i;
            }
        }
        if (video >= 0) {
            extractor.selectTrack(video);
        }
        if (audio >= 0) {
            extractor.selectTrack(audio);
        }
        return new int[]{video, audio};
    }

    /** Kopiuje próbki przeplatane czasem; zwraca ostatni czas próbki (µs, bez offsetu). */
    private static long copySamples(MediaExtractor extractor, int[] tracks, MediaMuxer muxer,
                                    int videoTrack, int audioTrack, long offsetUs) {
        ByteBuffer buffer = ByteBuffer.allocate(2 * 1024 * 1024);
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        long lastPts = 0;
        while (true) {
            int trackIndex = extractor.getSampleTrackIndex();
            if (trackIndex < 0) {
                break;
            }
            long sampleSize = extractor.getSampleSize();
            if (sampleSize > buffer.capacity()) {
                buffer = ByteBuffer.allocate((int) sampleSize + 1024);
            }
            buffer.clear();
            int size = extractor.readSampleData(buffer, 0);
            if (size < 0) {
                break;
            }
            long pts = extractor.getSampleTime();
            lastPts = Math.max(lastPts, pts);
            int outTrack = trackIndex == tracks[0] ? videoTrack : audioTrack;
            if (outTrack >= 0) {
                info.set(0, size, pts + offsetUs,
                        extractor.getSampleFlags() & MediaCodec.BUFFER_FLAG_KEY_FRAME);
                buffer.position(0);
                buffer.limit(size);
                muxer.writeSampleData(outTrack, buffer, info);
            }
            extractor.advance();
        }
        return lastPts;
    }

    private static int rotationOf(File file) {
        MediaMetadataRetriever retriever = new MediaMetadataRetriever();
        try {
            retriever.setDataSource(file.getAbsolutePath());
            String value = retriever.extractMetadata(
                    MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION);
            return value == null ? 0 : Integer.parseInt(value);
        } catch (Exception e) {
            return 0;
        } finally {
            try {
                retriever.release();
            } catch (Exception ignored) {
            }
        }
    }

    // ------------------------------------------------------------ rysowanie

    private static double clamp01(double v) {
        return Math.max(0, Math.min(1, v));
    }

    private static double easeOut(double v) {
        double p = clamp01(v);
        return 1 - Math.pow(1 - p, 3);
    }

    private static double easeOutBack(double v) {
        double p = clamp01(v);
        double c = 1.70158;
        return 1 + (c + 1) * Math.pow(p - 1, 3) + c * Math.pow(p - 1, 2);
    }

    /** Jedna klatka outro w czasie t (0..5 s) — jak w wersji exe. */
    static void drawOutroFrame(Canvas canvas, double t, int w, int h, String nick,
                               Bitmap channelImage, boolean[] elements) {
        Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        float unit = Math.min(w, h) / 720f;
        float cx = w / 2f;

        // tło: granatowy gradient
        paint.setShader(new LinearGradient(0, 0, 0, h,
                Color.rgb(13, 16, 38), Color.rgb(38, 20, 74), Shader.TileMode.CLAMP));
        canvas.drawRect(0, 0, w, h, paint);
        paint.setShader(null);

        // unoszące się kółka w tle
        paint.setColor(Color.argb(46, 255, 210, 31));
        for (int i = 0; i < 14; i++) {
            double seed = i * 137.5;
            float bx = (float) ((seed * 7.3) % w);
            float by = (float) (h - ((seed + t * (26 + i * 4)) % (h + 80)) + 40);
            float r = (5 + (i % 4) * 4) * unit;
            canvas.drawCircle(bx, by, r, paint);
        }

        // grafika kanału wylatuje z dołu z odbiciem
        float logoSize = 250 * unit;
        double p = easeOutBack(t / 0.9);
        float logoCy = (float) (h * 0.30 - (1 - p) * h * 0.75);
        float ringR = logoSize / 2 + (float) ((10 + 4 * Math.sin(t * 4)) * unit);
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeWidth(Math.max(3, 7 * unit));
        paint.setColor(Color.rgb(255, 210, 31));
        canvas.drawCircle(cx, logoCy, ringR, paint);
        paint.setStyle(Paint.Style.FILL);
        if (channelImage != null) {
            canvas.save();
            Path clip = new Path();
            clip.addCircle(cx, logoCy, logoSize / 2, Path.Direction.CW);
            canvas.clipPath(clip);
            int side = Math.min(channelImage.getWidth(), channelImage.getHeight());
            Rect src = new Rect((channelImage.getWidth() - side) / 2,
                    (channelImage.getHeight() - side) / 2,
                    (channelImage.getWidth() + side) / 2,
                    (channelImage.getHeight() + side) / 2);
            RectF dst = new RectF(cx - logoSize / 2, logoCy - logoSize / 2,
                    cx + logoSize / 2, logoCy + logoSize / 2);
            canvas.drawBitmap(channelImage, src, dst, paint);
            canvas.restore();
        } else {
            paint.setColor(Color.rgb(255, 46, 77));
            canvas.drawCircle(cx, logoCy, logoSize / 2, paint);
            drawIcon(canvas, "sub", cx, logoCy, logoSize * 0.32f, Color.WHITE);
        }

        // nick i napis główny
        double p2 = easeOut((t - 0.45) / 0.6);
        float bannerBottom = 0;
        if (p2 > 0) {
            String nickText = nick == null || nick.trim().isEmpty() ? "Mój kanał" : nick.trim();
            paint.setTypeface(Typeface.DEFAULT_BOLD);
            paint.setTextAlign(Paint.Align.CENTER);
            float nickSize = fitTextSize(paint, nickText, 64 * unit, w * 0.92f);
            paint.setTextSize(nickSize);
            paint.setColor(Color.argb((int) (255 * p2), 255, 255, 255));
            float ny = (float) (h * 0.30 + logoSize / 2 + 34 * unit + (1 - p2) * 60 * unit);
            canvas.drawText(nickText, cx, ny + nickSize * 0.85f, paint);

            double p3 = easeOut((t - 0.85) / 0.6);
            if (p3 > 0) {
                String main = "Subskrybuj po więcej!";
                float mainSize = fitTextSize(paint, main, 52 * unit, w * 0.86f);
                paint.setTextSize(mainSize);
                float tw = paint.measureText(main);
                float my = ny + 92 * unit;
                paint.setColor(Color.argb((int) (255 * p3), 255, 46, 77));
                canvas.drawRoundRect(new RectF(cx - tw / 2 - 34 * unit, my - 14 * unit,
                                cx + tw / 2 + 34 * unit, my + 78 * unit),
                        34 * unit, 34 * unit, paint);
                paint.setColor(Color.argb((int) (255 * p3), 255, 255, 255));
                canvas.drawText(main, cx, my + mainSize * 0.95f, paint);
                bannerBottom = my + 78 * unit;
            }
        }

        // zaznaczone elementy wyskakują po kolei na dole
        List<Integer> chosen = new ArrayList<>();
        for (int i = 0; i < Settings.ELEMENT_KEYS.length; i++) {
            if (elements != null && i < elements.length && elements[i]) {
                chosen.add(i);
            }
        }
        if (!chosen.isEmpty()) {
            int[] colors = {
                    Color.rgb(255, 46, 77), Color.rgb(255, 90, 140), Color.rgb(255, 190, 0),
                    Color.rgb(70, 180, 255), Color.rgb(47, 224, 138)};
            float slot = Math.min(230 * unit, (w * 0.92f) / chosen.size());
            float startX = cx - slot * (chosen.size() - 1) / 2;
            float baseY = h > w ? Math.max(h * 0.80f, bannerBottom + 150 * unit)
                    : h - 118 * unit;
            paint.setTypeface(Typeface.DEFAULT_BOLD);
            paint.setTextAlign(Paint.Align.CENTER);
            for (int i = 0; i < chosen.size(); i++) {
                int kind = chosen.get(i);
                double ep = easeOutBack((t - 1.6 - i * 0.28) / 0.55);
                if (ep <= 0.01) {
                    continue;
                }
                float ex = startX + i * slot;
                float ey = (float) (baseY - (1 - ep) * 80 * unit
                        + Math.sin(t * 3 + i) * 4 * unit);
                float r = (float) (44 * unit * (0.6 + 0.4 * ep));
                paint.setColor(colors[kind]);
                canvas.drawCircle(ex, ey, r, paint);
                drawIcon(canvas, Settings.ELEMENT_KEYS[kind], ex, ey, r * 0.62f, Color.WHITE);
                String label = Settings.ELEMENT_LABELS[kind];
                float labelSize = fitTextSize(paint, label, 30 * unit, slot * 0.98f);
                paint.setTextSize(labelSize);
                paint.setColor(Color.argb((int) (255 * Math.min(1, ep)), 255, 255, 255));
                canvas.drawText(label, ex, ey + r + 10 * unit + labelSize, paint);
            }
        }
    }

    private static float fitTextSize(Paint paint, String text, float wanted, float maxWidth) {
        paint.setTextSize(wanted);
        float measured = paint.measureText(text);
        if (measured > maxWidth && measured > 0) {
            return wanted * maxWidth / measured;
        }
        return wanted;
    }

    /** Proste białe ikonki elementów outro, rysowane kształtami. */
    private static void drawIcon(Canvas canvas, String kind, float cx, float cy, float r,
                                 int color) {
        Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        paint.setColor(color);
        paint.setStyle(Paint.Style.FILL);
        Path path = new Path();
        switch (kind) {
            case "sub": // trójkąt play
                path.moveTo(cx - r * 0.55f, cy - r * 0.8f);
                path.lineTo(cx + r * 0.85f, cy);
                path.lineTo(cx - r * 0.55f, cy + r * 0.8f);
                path.close();
                canvas.drawPath(path, paint);
                break;
            case "like": // serce
                canvas.drawCircle(cx - r * 0.42f, cy - r * 0.35f, r * 0.48f, paint);
                canvas.drawCircle(cx + r * 0.42f, cy - r * 0.35f, r * 0.48f, paint);
                path.moveTo(cx - r * 0.88f, cy - r * 0.05f);
                path.lineTo(cx + r * 0.88f, cy - r * 0.05f);
                path.lineTo(cx, cy + r * 0.95f);
                path.close();
                canvas.drawPath(path, paint);
                break;
            case "bell": // dzwoneczek
                path.moveTo(cx - r * 0.75f, cy + r * 0.55f);
                path.quadTo(cx - r * 0.75f, cy - r * 0.75f, cx, cy - r * 0.85f);
                path.quadTo(cx + r * 0.75f, cy - r * 0.75f, cx + r * 0.75f, cy + r * 0.55f);
                path.close();
                canvas.drawPath(path, paint);
                canvas.drawRect(cx - r * 0.9f, cy + r * 0.5f, cx + r * 0.9f, cy + r * 0.68f, paint);
                canvas.drawCircle(cx, cy + r * 0.88f, r * 0.22f, paint);
                canvas.drawCircle(cx, cy - r * 0.95f, r * 0.18f, paint);
                break;
            case "comment": // dymek z kropkami
                canvas.drawRoundRect(new RectF(cx - r * 0.95f, cy - r * 0.8f,
                        cx + r * 0.95f, cy + r * 0.45f), r * 0.35f, r * 0.35f, paint);
                path.moveTo(cx - r * 0.45f, cy + r * 0.4f);
                path.lineTo(cx - r * 0.45f, cy + r * 0.95f);
                path.lineTo(cx + r * 0.15f, cy + r * 0.4f);
                path.close();
                canvas.drawPath(path, paint);
                paint.setColor(Color.rgb(20, 22, 55));
                for (int i = -1; i <= 1; i++) {
                    canvas.drawCircle(cx + i * r * 0.45f, cy - r * 0.18f, r * 0.13f, paint);
                }
                break;
            case "share": // strzałka udostępniania
                path.moveTo(cx + r * 0.15f, cy - r * 0.95f);
                path.lineTo(cx + r * 0.95f, cy - r * 0.15f);
                path.lineTo(cx + r * 0.15f, cy - r * 0.15f);
                path.close();
                canvas.drawPath(path, paint);
                canvas.drawRect(cx - r * 0.05f, cy - r * 0.45f, cx + r * 0.35f, cy - r * 0.1f, paint);
                paint.setStyle(Paint.Style.STROKE);
                paint.setStrokeWidth(Math.max(3, r * 0.34f));
                canvas.drawArc(new RectF(cx - r * 0.95f, cy - r * 0.55f,
                        cx + r * 0.35f, cy + r * 0.95f), 90, 180, false, paint);
                break;
            default:
                break;
        }
    }
}
