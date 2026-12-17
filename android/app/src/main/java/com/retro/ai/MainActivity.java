package com.retro.ai;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * Retro AI: a thin private shell around the Retro web UI running on YOUR computer.
 * It holds no data and no brain. It stores only the server address you typed.
 * It will only ever show that one address; any other link opens in your browser.
 */
public class MainActivity extends Activity {
    private static final String PREFS = "retro";
    private static final String KEY_URL = "url";
    private static final int REQ_MIC = 7;
    private static final int BG = Color.parseColor("#0f1419");
    private static final int FG = Color.parseColor("#e8edf2");
    private static final int ACCENT = Color.parseColor("#2dd4bf");

    private WebView web;
    private Uri base;
    private PermissionRequest pendingMic;
    private boolean errorShown;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        String url = prefs().getString(KEY_URL, "");
        if (url.isEmpty()) {
            showSetup(null);
        } else {
            showWeb(url);
        }
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    // ---------- native screens ----------
    private LinearLayout column() {
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.VERTICAL);
        l.setGravity(Gravity.CENTER);
        l.setBackgroundColor(BG);
        l.setLayoutDirection(View.LAYOUT_DIRECTION_RTL);
        int p = (int) (28 * getResources().getDisplayMetrics().density);
        l.setPadding(p, p, p, p);
        return l;
    }

    private TextView text(String s, int sp, int color) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(sp);
        t.setTextColor(color);
        t.setGravity(Gravity.CENTER);
        t.setPadding(0, 12, 0, 12);
        return t;
    }

    private Button button(String s) {
        Button b = new Button(this);
        b.setText(s);
        b.setTextColor(Color.parseColor("#04201d"));
        b.setBackgroundColor(ACCENT);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = 24;
        b.setLayoutParams(lp);
        return b;
    }

    private void showSetup(String message) {
        destroyWeb();
        LinearLayout l = column();
        l.addView(text("ريترو", 26, FG));
        l.addView(text("اكتب عنوان ريترو على جهازك\nمثلاً: https://my-pc.tailnet-name.ts.net", 15, Color.parseColor("#8794a3")));
        final EditText in = new EditText(this);
        in.setSingleLine(true);
        in.setTextColor(FG);
        in.setHintTextColor(Color.parseColor("#8794a3"));
        in.setHint("https://...");
        in.setText(prefs().getString(KEY_URL, ""));
        in.setGravity(Gravity.CENTER);
        l.addView(in);
        final TextView msg = text(message == null ? "" : message, 14, Color.parseColor("#f87171"));
        l.addView(msg);
        Button go = button("حفظ وفتح");
        go.setOnClickListener(v -> {
            String url = normalize(in.getText().toString());
            if (url == null) {
                msg.setText("العنوان مش مظبوط. لازم يبدأ بـ http:// أو https://");
                return;
            }
            prefs().edit().putString(KEY_URL, url).apply();
            showWeb(url);
        });
        l.addView(go);
        setContentView(l);
    }

    private void showError(String detail) {
        if (errorShown) return;
        errorShown = true;
        final String url = prefs().getString(KEY_URL, "");
        destroyWeb();
        LinearLayout l = column();
        l.addView(text("مقدرتش أوصل لريترو", 22, FG));
        l.addView(text("اتأكد إن الكمبيوتر شغّال وبرنامج ريترو شغّال،\nوإن Tailscale متوصّل على التليفون.", 15, Color.parseColor("#8794a3")));
        l.addView(text(detail == null ? "" : detail, 12, Color.parseColor("#f87171")));
        Button retry = button("إعادة المحاولة");
        retry.setOnClickListener(v -> showWeb(url));
        l.addView(retry);
        Button change = button("تغيير العنوان");
        change.setOnClickListener(v -> showSetup(null));
        l.addView(change);
        setContentView(l);
    }

    // ---------- the web view ----------
    private String normalize(String s) {
        s = s.trim();
        if (s.isEmpty()) return null;
        if (!s.startsWith("http://") && !s.startsWith("https://")) s = "https://" + s;
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        Uri u = Uri.parse(s);
        if (u.getHost() == null || u.getHost().isEmpty()) return null;
        return s;
    }

    private static int portOf(Uri u) {
        if (u.getPort() != -1) return u.getPort();
        return "https".equalsIgnoreCase(u.getScheme()) ? 443 : 80;
    }

    private boolean sameOrigin(Uri u) {
        return base != null && u != null && u.getScheme() != null && u.getHost() != null
                && u.getScheme().equalsIgnoreCase(base.getScheme())
                && u.getHost().equalsIgnoreCase(base.getHost())
                && portOf(u) == portOf(base);
    }

    private void destroyWeb() {
        if (web != null) {
            web.destroy();
            web = null;
        }
    }

    private void showWeb(String url) {
        destroyWeb();
        errorShown = false;
        base = Uri.parse(url);
        web = new WebView(this);
        web.setBackgroundColor(BG);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager cm = CookieManager.getInstance();
        cm.setAcceptCookie(true);
        cm.setAcceptThirdPartyCookies(web, false);
        web.addJavascriptInterface(new Bridge(), "RetroApp");

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri t = request.getUrl();
                if (sameOrigin(t)) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, t));   // other sites: system browser
                } catch (Exception ignored) {
                }
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) showError(String.valueOf(error.getDescription()));
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(() -> {
                    boolean mic = false;
                    for (String r : request.getResources()) {
                        if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(r)) mic = true;
                    }
                    if (!mic || !sameOrigin(request.getOrigin())) {
                        request.deny();
                        return;
                    }
                    if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                        request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
                    } else {
                        pendingMic = request;
                        requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_MIC);
                    }
                });
            }

            @Override
            public void onPermissionRequestCanceled(PermissionRequest request) {
                if (pendingMic == request) pendingMic = null;
            }
        });

        setContentView(web);
        web.loadUrl(url);
    }

    /** Lets the web page offer a "change server" button inside the app. */
    private class Bridge {
        @JavascriptInterface
        public void changeServer() {
            runOnUiThread(() -> showSetup(null));
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code, permissions, results);
        if (code == REQ_MIC && pendingMic != null) {
            if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) {
                pendingMic.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            } else {
                pendingMic.deny();
            }
            pendingMic = null;
        }
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();   // keep the login across app restarts
    }

    @Override
    protected void onDestroy() {
        destroyWeb();
        super.onDestroy();
    }
}
