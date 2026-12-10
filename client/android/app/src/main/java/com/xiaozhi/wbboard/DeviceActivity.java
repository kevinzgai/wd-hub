package com.xiaozhi.wbboard;

import android.graphics.Color;
import android.graphics.drawable.ColorDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.util.Log;
import android.view.KeyEvent;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import androidx.annotation.NonNull;
import androidx.appcompat.app.AppCompatActivity;

/**
 * 网络屏模式：把手机变成第二块 WorkBuddy 设备屏。
 *
 * 之前走 BLE GATT Server（WbBleServer），但 Windows WinRT 连 Android 随机地址
 * 设备时 service discovery 频繁卡死（实测多次重试全超时，手机侧回调却正常），
 * 是 Windows 蓝牙驱动竞态。改为走局域网 HTTP：
 *   - 页面：http://<主机IP>:8080/device-screen（服务端托管）
 *   - 下行：EventSource /api/phone/stream（H5 自己订阅）
 *   - 上行：fetch POST /api/phone/uplink（H5 自己提交）
 * 本 Activity 只提供 WebView 容器 + 设置页保存的服务地址，不再碰蓝牙。
 */
public class DeviceActivity extends AppCompatActivity {

    private static final String TAG = "DeviceActivity";
    private static final String PREFS = "wbboard";
    private static final String KEY_URL = "server_url";

    private WebView web;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setBackgroundDrawable(new ColorDrawable(Color.parseColor("#04070c")));
        web = new WebView(this);
        web.setBackgroundColor(Color.parseColor("#04070c"));
        setContentView(web);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setSupportZoom(false);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
                Uri uri = req.getUrl();
                if ("wbboard".equals(uri.getScheme()) && "back".equals(uri.getHost())) {
                    finish();
                    return true;
                }
                return false;
            }
            @Override
            public void onReceivedError(WebView v, WebResourceRequest req,
                                        android.webkit.WebResourceError err) {
                Log.w(TAG, "load error: " + req.getUrl() + " -> " + err.getDescription());
                Toast.makeText(DeviceActivity.this, "加载失败，请确认主机地址与端口",
                        Toast.LENGTH_LONG).show();
            }
        });

        // 优先读 intent extra（adb/深链接直接指定主机地址），其次 SharedPreferences。
        String base = getIntent().getStringExtra("url");
        if (base == null || base.trim().isEmpty()) {
            base = getSharedPreferences(PREFS, MODE_PRIVATE).getString(KEY_URL, null);
        }
        if (base == null || base.trim().isEmpty()) {
            Toast.makeText(this, "请先在设置页保存主机地址", Toast.LENGTH_LONG).show();
            finish();
            return;
        }
        String url = base.endsWith("/") ? base + "device-screen" : base + "/device-screen";
        Log.i(TAG, "loading " + url);
        web.loadUrl(url);
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK) { finish(); return true; }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onDestroy() {
        if (web != null) web.destroy();
        super.onDestroy();
    }
}
