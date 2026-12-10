package com.xiaozhi.wbboard;

import android.Manifest;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothGatt;
import android.bluetooth.BluetoothGattCharacteristic;
import android.bluetooth.BluetoothGattDescriptor;
import android.bluetooth.BluetoothGattServer;
import android.bluetooth.BluetoothGattServerCallback;
import android.bluetooth.BluetoothGattService;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothProfile;
import android.bluetooth.le.AdvertiseCallback;
import android.bluetooth.le.AdvertiseData;
import android.bluetooth.le.AdvertiseSettings;
import android.bluetooth.le.BluetoothLeAdvertiser;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;

import androidx.core.app.ActivityCompat;

import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.LinkedList;
import java.util.List;
import java.util.UUID;

/**
 * 安卓端 BLE GATT Server —— 把手机模拟成一块 ESP32 WorkBuddy 屏。
 *
 * 与 device/main/wb_ble.c 逐点对齐：
 *   · Service UUID  4fafc201-1fb5-459e-8fcc-c5c9c331914b
 *   · Char   UUID   beb5483e-36e1-4688-b7f5-ea07361b26a8（WRITE|WRITE_NO_RSP|NOTIFY）
 *   · 广播名        "WorkBuddy Phone"（主机端 PHONE_DEVICE_NAME，独立扫描）
 *   · 下行帧        主机写入的 JSON 不带换行，按花括号配平切帧（字符串内的 {} 不算）
 *   · 上行帧        一律 JSON + '\n'，按 MTU 切片，切片过程持锁不插帧
 *   · hello         主机订阅 notify 后发一次，声明 fw/proto/caps
 *
 * 主机（server/wb_app.py）侧把它当第二块屏：下行广播、上行 key/ask_answer
 * 复用全局处理。手机掉线绝不影响 ESP32 主链路。
 *
 * 使用：new WbBleServer(ctx, callback).start() / stop()
 */
public class WbBleServer {

    public static final String TAG = "WbBleServer";

    public static final UUID SERVICE_UUID = UUID.fromString("4fafc201-1fb5-459e-8fcc-c5c9c331914b");
    public static final UUID CHAR_UUID   = UUID.fromString("beb5483e-36e1-4688-b7f5-ea07361b26a8");
    public static final String DEVICE_NAME = "WorkBuddy Phone";

    /** 固件版本 / 协议 / 能力位（与主机 _handle_hello 对齐） */
    private static final String FW_VERSION = "1.0.0-android";
    private static final int PROTO_VERSION = 1;
    /** bit3=count语义(新) bit5=语音上行(手机不开) —— 只声明必要能力 */
    private static final int CAPS = 1 << 3;

    /** 上行帧回调（Java → 调用方发到 UI / 记录） */
    public interface Callback {
        /** 收到主机下行帧（完整 JSON 字符串，已切好） */
        void onFrame(String json);
        /** 连接状态变化 */
        void onConnection(boolean connected, String address);
        /** 日志/错误（用于 UI 显示） */
        void onLog(String msg);
    }

    private final Context ctx;
    private final Callback cb;
    private final Handler main = new Handler(Looper.getMainLooper());

    private BluetoothManager btMgr;
    private BluetoothAdapter adapter;
    private BluetoothLeAdvertiser advertiser;
    private BluetoothGattServer gattServer;
    private BluetoothDevice peer;
    private boolean started = false;
    private boolean subscribed = false;
    /** setIncludeDeviceName 广播的是系统蓝牙名，临时改成 DEVICE_NAME，退出时恢复 */
    private String origBtName = null;

    /** 下行按花括号配平的接收缓冲 */
    private final StringBuilder rx = new StringBuilder();
    /** notify 切片串行锁（防止 hello/key 插进语音帧切片中间） */
    private final Object txLock = new Object();
    private int mtu = 23; // ATT 默认，连接后由 onMtuChanged 更新；保守起步

    public WbBleServer(Context ctx, Callback cb) {
        this.ctx = ctx.getApplicationContext();
        this.cb = cb;
    }

    /** 运行时权限是否已齐（Android 12+ 三项，旧版只需 LOCATION） */
    public static boolean hasPermissions(Context ctx) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            return ActivityCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_ADVERTISE) == PackageManager.PERMISSION_GRANTED
                && ActivityCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED;
        }
        return ActivityCompat.checkSelfPermission(ctx, Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED;
    }

    public static String[] requiredPermissions() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            return new String[]{Manifest.permission.BLUETOOTH_ADVERTISE,
                                Manifest.permission.BLUETOOTH_CONNECT};
        }
        return new String[]{Manifest.permission.ACCESS_FINE_LOCATION};
    }

    public boolean start() {
        if (started) return true;
        btMgr = (BluetoothManager) ctx.getSystemService(Context.BLUETOOTH_SERVICE);
        if (btMgr == null) { log("拿不到 BluetoothManager"); return false; }
        adapter = btMgr.getAdapter();
        if (adapter == null) { log("设备无 BLE 硬件"); return false; }
        if (!adapter.isEnabled()) { log("蓝牙未开启，请先打开系统蓝牙"); return false; }
        if (!hasPermissions(ctx)) { log("BLE 权限未授予"); return false; }

        // 蓝牙状态广播：系统关蓝牙时停 advertise，避免反复失败
        ctx.registerReceiver(btStateReceiver, new IntentFilter(BluetoothAdapter.ACTION_STATE_CHANGED));

        gattServer = btMgr.openGattServer(ctx, gattCallback);
        if (gattServer == null) { log("openGattServer 失败"); return false; }

        BluetoothGattService svc = new BluetoothGattService(SERVICE_UUID,
                BluetoothGattService.SERVICE_TYPE_PRIMARY);
        BluetoothGattCharacteristic chr = new BluetoothGattCharacteristic(CHAR_UUID,
                BluetoothGattCharacteristic.PROPERTY_WRITE
                        | BluetoothGattCharacteristic.PROPERTY_WRITE_NO_RESPONSE
                        | BluetoothGattCharacteristic.PROPERTY_NOTIFY,
                BluetoothGattCharacteristic.PERMISSION_WRITE);
        chr.setValue("");
        // CCCD：bleak 的 start_notify() 会写 0x2902 来订阅 notify，没有它订阅必失败。
        BluetoothGattDescriptor cccd = new BluetoothGattDescriptor(
                UUID.fromString("00002902-0000-1000-8000-00805f9b34fb"),
                BluetoothGattDescriptor.PERMISSION_READ | BluetoothGattDescriptor.PERMISSION_WRITE);
        cccd.setValue(BluetoothGattDescriptor.DISABLE_NOTIFICATION_VALUE);
        chr.addDescriptor(cccd);
        svc.addCharacteristic(chr);
        if (!gattServer.addService(svc)) {
            log("GATT Service 注册失败");
            gattServer.close(); gattServer = null;
            return false;
        }

        // 广播包里的设备名取自系统蓝牙名，不是 DEVICE_NAME 常量。
        // 主机端按 "WorkBuddy Phone" 扫描，所以临时改系统名，退出时恢复。
        try {
            origBtName = adapter.getName();
            if (!DEVICE_NAME.equals(origBtName)) {
                if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S
                        || ActivityCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_CONNECT)
                            == PackageManager.PERMISSION_GRANTED) {
                    adapter.setName(DEVICE_NAME);
                    log("系统蓝牙名临时改为 " + DEVICE_NAME + "（原 " + origBtName + "）");
                } else {
                    log("无 BLUETOOTH_CONNECT 权限，无法改广播名，主机可能扫不到");
                }
            }
        } catch (Exception e) {
            log("改蓝牙名失败: " + e.getMessage());
        }

        advertiser = adapter.getBluetoothLeAdvertiser();
        if (advertiser == null) { log("设备不支持 BLE 广播"); stop(); return false; }
        startAdvertising();
        started = true;
        log("BLE Server 已启动，广播 " + DEVICE_NAME);
        return true;
    }

    private final AdvertiseCallback advCallback = new AdvertiseCallback() {
        @Override public void onStartSuccess(AdvertiseSettings settingsInEffect) {
            log("广播成功" + (settingsInEffect != null ? " txPower=" + settingsInEffect.getTxPowerLevel() : ""));
        }
        @Override public void onStartFailure(int errorCode) {
            log("广播失败 errorCode=" + errorCode + "（" + advErr(errorCode) + "）");
        }
    };

    private String advErr(int c) {
        switch (c) {
            case AdvertiseCallback.ADVERTISE_FAILED_DATA_TOO_LARGE: return "数据超长";
            case AdvertiseCallback.ADVERTISE_FAILED_TOO_MANY_ADVERTISERS: return "广播实例已满";
            case AdvertiseCallback.ADVERTISE_FAILED_ALREADY_STARTED: return "已在广播";
            case AdvertiseCallback.ADVERTISE_FAILED_INTERNAL_ERROR: return "内部错误";
            case AdvertiseCallback.ADVERTISE_FAILED_FEATURE_UNSUPPORTED: return "不支持";
            default: return "未知";
        }
    }

    private void startAdvertising() {
        AdvertiseSettings settings = new AdvertiseSettings.Builder()
                .setAdvertiseMode(AdvertiseSettings.ADVERTISE_MODE_LOW_LATENCY)
                .setConnectable(true)
                .setTimeout(0)
                .setTxPowerLevel(AdvertiseSettings.ADVERTISE_TX_POWER_HIGH)
                .build();
        AdvertiseData data = new AdvertiseData.Builder()
                .setIncludeDeviceName(true)
                // 128-bit Service UUID 占 18 字节 + 设备名 16 字节 > legacy 广告包 31 字节上限，
                // 底层返回 status 18（advertise data too large）。主机端按广播名扫描，
                // 连接后直接按 CHAR_UUID 订阅，广告包里不需要带 Service UUID。
                .build();
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
                    && ActivityCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_ADVERTISE)
                        != PackageManager.PERMISSION_GRANTED) return;
            advertiser.startAdvertising(settings, data, advCallback);
        } catch (Exception e) {
            log("startAdvertising 异常: " + e.getMessage());
        }
    }

    private void stopAdvertising() {
        if (advertiser == null) return;
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
                    && ActivityCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_ADVERTISE)
                        != PackageManager.PERMISSION_GRANTED) return;
            advertiser.stopAdvertising(advCallback);
        } catch (Exception e) {
            log("stopAdvertising 异常: " + e.getMessage());
        }
    }

    private final BroadcastReceiver btStateReceiver = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent intent) {
            if (!BluetoothAdapter.ACTION_STATE_CHANGED.equals(intent.getAction())) return;
            int state = intent.getIntExtra(BluetoothAdapter.EXTRA_STATE, -1);
            if (state == BluetoothAdapter.STATE_OFF) {
                log("系统蓝牙关闭");
                stopAdvertising();
            } else if (state == BluetoothAdapter.STATE_ON && started) {
                startAdvertising();
            }
        }
    };

    private final BluetoothGattServerCallback gattCallback = new BluetoothGattServerCallback() {
        @Override
        public void onConnectionStateChange(BluetoothDevice device, int status, int newState) {
            if (newState == BluetoothProfile.STATE_CONNECTED) {
                peer = device;
                mtu = 23; // 新连接回到默认，等 onMtuChanged
                subscribed = false;
                log("主机已连接 " + safeAddr(device));
                main.post(() -> { if (cb != null) cb.onConnection(true, safeAddr(device)); });
            } else if (newState == BluetoothProfile.STATE_DISCONNECTED) {
                log("主机断开，重启广播");
                peer = null;
                subscribed = false;
                synchronized (rx) { rx.setLength(0); }
                main.post(() -> { if (cb != null) cb.onConnection(false, null); });
                stopAdvertising();
                startAdvertising(); // B-01：断连立刻重播，否则主机再也扫不到
            }
        }

        @Override
        public void onCharacteristicWriteRequest(BluetoothDevice device, int requestId,
                BluetoothGattCharacteristic characteristic, boolean preparedWrite,
                boolean responseNeeded, int offset, byte[] value) {
            if (!CHAR_UUID.equals(characteristic.getUuid())) return;
            if (responseNeeded) {
                try { gattServer.sendResponse(device, requestId, BluetoothGatt.GATT_SUCCESS, 0, null); }
                catch (Exception e) { log("sendResponse 异常: " + e.getMessage()); }
            }
            if (value == null || value.length == 0) return;
            // 与固件一致：追加到 rx，按花括号配平切帧
            synchronized (rx) {
                rx.append(new String(value, StandardCharsets.UTF_8));
                drainFrames();
            }
        }

        @Override
        public void onDescriptorWriteRequest(BluetoothDevice device, int requestId,
                android.bluetooth.BluetoothGattDescriptor descriptor, boolean preparedWrite,
                boolean responseNeeded, int offset, byte[] value) {
            if (responseNeeded) {
                try { gattServer.sendResponse(device, requestId, BluetoothGatt.GATT_SUCCESS, 0, null); }
                catch (Exception e) { /* 忽略 */ }
            }
            // CCCD 写入：0x0001=通知开启，0x0002=指示开启 —— 两者都算已订阅。
            checkSubscribe(value);
        }

        @Override
        public void onNotificationSent(BluetoothDevice device, int status) {
            // notify 完成回调；下一片由 sendString 的循环推进（见 sendString）
        }

        @Override
        public void onMtuChanged(BluetoothDevice device, int mtu) {
            WbBleServer.this.mtu = mtu;
            log("MTU=" + mtu);
        }

        @Override
        public void onServiceAdded(int status, BluetoothGattService service) {
            if (status != BluetoothGatt.GATT_SUCCESS) log("onServiceAdded status=" + status);
        }
    };

    /** 订阅变化：由 descriptor 写入间接判断（Android GATT Server 无直接 onSubscribe）。 */
    private void checkSubscribe(byte[] value) {
        if (value != null && value.length > 0
                && (value[0] == 1 || value[0] == 2)) {
            if (!subscribed) {
                subscribed = true;
                log("主机已订阅 notify，补发 hello");
                sendHello();
            }
        }
    }

    /** 下行切帧：花括号配平（忽略字符串内的括号），换行截断（语音轮询帧） */
    private void drainFrames() {
        while (rx.length() > 0) {
            int depth = 0;
            boolean inStr = false, escaped = false;
            int end = -1;
            for (int i = 0; i < rx.length(); i++) {
                char c = rx.charAt(i);
                if (c == '\n') { end = i; break; }
                if (inStr) {
                    if (escaped) escaped = false;
                    else if (c == '\\') escaped = true;
                    else if (c == '"') inStr = false;
                    continue;
                }
                if (c == '"') inStr = true;
                else if (c == '{') depth++;
                else if (c == '}') {
                    depth--;
                    if (depth == 0) { end = i + 1; break; }
                }
            }
            if (end < 0) {
                // 无完整帧：防溢出，保留尾部防切下一帧头
                if (rx.length() > 2048) {
                    log("接收缓冲溢出，丢弃");
                    rx.setLength(0);
                }
                return;
            }
            String frame = rx.substring(0, end);
            int consume = end + ((end < rx.length() && rx.charAt(end) == '\n') ? 1 : 0);
            rx.delete(0, consume);
            if (!frame.trim().isEmpty()) {
                final String f = frame;
                main.post(() -> { if (cb != null) cb.onFrame(f); });
                // 语音轮询帧：回一行语音占位（手机最小闭环不录音，回空行避免主机空等）
                if (f.contains("\"voice\"") && f.contains("poll")) {
                    // 不回：主机 voice loop 在手机未声明 CAP_VOICE 时会降频，且不阻塞
                }
            }
        }
    }

    /** 发 hello 握手帧（主机 _handle_hello 认这个） */
    public void sendHello() {
        String hello = "{\"type\":\"hello\",\"fw\":\"" + FW_VERSION
                + "\",\"proto\":" + PROTO_VERSION + ",\"caps\":" + CAPS + "}\n";
        sendString(hello);
    }

    /** 发裸文本 ACK（主机 _handle_ack_text 认 OK_CFG / ERR_JSON 等） */
    public void sendAck(String ack) { sendString(ack + "\n"); }

    /** 发上行 JSON 帧（自动补 \n），如 key / ask_answer / battery */
    public void sendJson(String json) {
        if (json == null) return;
        if (!json.endsWith("\n")) json = json + "\n";
        sendString(json);
    }

    /** 按 MTU 切片发送，切片全程持 txLock 不插帧（对齐 wb_ble_send） */
    private void sendString(String text) {
        final byte[] bytes = text.getBytes(StandardCharsets.UTF_8);
        synchronized (txLock) {
            if (gattServer == null || peer == null || !subscribed) {
                log("上行放弃：未连接或未订阅");
                return;
            }
            int chunk = Math.max(20, mtu - 3);
            int sent = 0;
            while (sent < bytes.length) {
                int n = Math.min(chunk, bytes.length - sent);
                byte[] part = Arrays.copyOfRange(bytes, sent, sent + n);
                try {
                    BluetoothGattCharacteristic chr = gattServer.getService(SERVICE_UUID)
                            .getCharacteristic(CHAR_UUID);
                    chr.setValue(part);
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
                            && ActivityCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_CONNECT)
                                != PackageManager.PERMISSION_GRANTED) return;
                    boolean ok = gattServer.notifyCharacteristicChanged(peer, chr, false);
                    if (!ok) { log("notify 失败 sent=" + sent); break; }
                    sent += n;
                } catch (Exception e) {
                    log("notify 异常: " + e.getMessage());
                    break;
                }
            }
        }
    }

    public void stop() {
        started = false;
        try { ctx.unregisterReceiver(btStateReceiver); } catch (Exception e) { /* 未注册 */ }
        stopAdvertising();
        // close() 会断开所有连接，无需显式 disconnect（且该 API 在较新 SDK 已隐藏）
        if (gattServer != null) { gattServer.close(); gattServer = null; }
        // 恢复系统蓝牙名
        if (origBtName != null && adapter != null) {
            try {
                if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S
                        || ActivityCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_CONNECT)
                            == PackageManager.PERMISSION_GRANTED) {
                    adapter.setName(origBtName);
                    log("系统蓝牙名已恢复为 " + origBtName);
                }
            } catch (Exception e) { /* 忽略 */ }
            origBtName = null;
        }
        peer = null;
        subscribed = false;
        log("BLE Server 已停止");
    }

    public boolean isStarted() { return started; }

    private String safeAddr(BluetoothDevice d) {
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
                    && ActivityCompat.checkSelfPermission(ctx, Manifest.permission.BLUETOOTH_CONNECT)
                        != PackageManager.PERMISSION_GRANTED) return "unknown";
            return d.getAddress();
        } catch (Exception e) { return "unknown"; }
    }

    private void log(String m) {
        Log.d(TAG, m);
        main.post(() -> { if (cb != null) cb.onLog(m); });
    }
}
