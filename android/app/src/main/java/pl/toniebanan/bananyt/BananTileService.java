package pl.toniebanan.bananyt;

import android.app.PendingIntent;
import android.content.Intent;
import android.graphics.drawable.Icon;
import android.os.Build;
import android.service.quicksettings.Tile;
import android.service.quicksettings.TileService;

/**
 * Kafelek BananYT w szybkich ustawieniach (tam, gdzie Wi-Fi i Bluetooth).
 * Kliknięcie: start nagrywania, drugie kliknięcie: stop.
 */
public class BananTileService extends TileService {

    @Override
    public void onStartListening() {
        super.onStartListening();
        updateTile();
    }

    @Override
    public void onTileAdded() {
        super.onTileAdded();
        updateTile();
    }

    @Override
    public void onClick() {
        super.onClick();
        if (RecorderService.state == RecorderService.STATE_RECORDING
                || RecorderService.state == RecorderService.STATE_PAUSED) {
            RecorderService.sendAction(this, RecorderService.ACTION_STOP);
            updateTile();
            return;
        }
        if (RecorderService.state == RecorderService.STATE_FINISHING) {
            return;
        }
        // Start: otwieramy aplikację, bo Android wymaga zgody na nagrywanie
        // ekranu w okienku systemowym — aplikacja pokaże je od razu.
        Intent intent = new Intent(this, MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_CLEAR_TOP
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP)
                .putExtra(MainActivity.EXTRA_AUTOSTART, true);
        if (Build.VERSION.SDK_INT >= 34) {
            PendingIntent pending = PendingIntent.getActivity(this, 0, intent,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
            startActivityAndCollapse(pending);
        } else {
            //noinspection deprecation
            startActivityAndCollapse(intent);
        }
    }

    private void updateTile() {
        Tile tile = getQsTile();
        if (tile == null) {
            return;
        }
        tile.setIcon(Icon.createWithResource(this, R.drawable.ic_tile));
        tile.setLabel("BananYT");
        switch (RecorderService.state) {
            case RecorderService.STATE_RECORDING:
                tile.setState(Tile.STATE_ACTIVE);
                if (Build.VERSION.SDK_INT >= 29) {
                    tile.setSubtitle("Nagrywa — kliknij STOP");
                }
                break;
            case RecorderService.STATE_PAUSED:
                tile.setState(Tile.STATE_ACTIVE);
                if (Build.VERSION.SDK_INT >= 29) {
                    tile.setSubtitle("Pauza — kliknij STOP");
                }
                break;
            case RecorderService.STATE_FINISHING:
                tile.setState(Tile.STATE_ACTIVE);
                if (Build.VERSION.SDK_INT >= 29) {
                    tile.setSubtitle("Doklejam outro…");
                }
                break;
            default:
                tile.setState(Tile.STATE_INACTIVE);
                if (Build.VERSION.SDK_INT >= 29) {
                    tile.setSubtitle("Start nagrywania");
                }
                break;
        }
        tile.updateTile();
    }
}
