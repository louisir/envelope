package com.iamlouis.envelope;

import android.app.Instrumentation;
import android.graphics.PixelFormat;
import android.hardware.HardwareBuffer;
import android.media.ImageReader;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import io.flutter.embedding.engine.FlutterEngine;
import io.flutter.embedding.engine.dart.DartExecutor;
import io.flutter.embedding.engine.renderer.FlutterRenderer;
import io.flutter.plugin.common.MethodChannel;
import java.security.KeyStore;
import java.util.Arrays;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

// Packaged only into the separate instrumentation APK. There is no Activity.
public final class Net01 extends Instrumentation {
    private final CountDownLatch done = new CountDownLatch(1);
    private FlutterEngine engine;
    private ImageReader surface;
    private volatile int frames = 0;
    private volatile String result = "timeout";

    @Override public void onCreate(Bundle args) { super.onCreate(args); start(); }

    private byte[] protect(byte[] data, boolean seal) throws Exception {
        KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
        ks.load(null);
        String alias = "net01_private";
        if (!ks.containsAlias(alias) && seal) {
            KeyGenerator key = KeyGenerator.getInstance("AES","AndroidKeyStore");
            key.init(new KeyGenParameterSpec.Builder(alias,KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build());
            key.generateKey();
        }
        SecretKey key = (SecretKey)ks.getKey(alias,null);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        if (seal) {
            cipher.init(Cipher.ENCRYPT_MODE,key);
            byte[] encrypted = cipher.doFinal(data);
            byte[] ret = Arrays.copyOf(cipher.getIV(),12+encrypted.length);
            System.arraycopy(encrypted,0,ret,12,encrypted.length);
            return ret;
        }
        cipher.init(Cipher.DECRYPT_MODE,key,new GCMParameterSpec(128,data,0,12));
        return cipher.doFinal(data,12,data.length-12);
    }

    @Override public void onStart() {
        try {
            runOnMainSync(() -> {
                if (!"com.iamlouis.envelope.net01".equals(getTargetContext().getPackageName())
                    || !BuildConfig.ENVELOPE_PRIVATE_LAB || !BuildConfig.DEBUG) throw new IllegalStateException();
                engine = new FlutterEngine(getTargetContext());
                new MethodChannel(engine.getDartExecutor().getBinaryMessenger(),"net01").setMethodCallHandler((call,reply)->{
                    try {
                        switch (call.method) {
                            case "dir": reply.success(getTargetContext().getFilesDir().getAbsolutePath()); break;
                            case "seal": case "open":
                                reply.success(protect((byte[])call.arguments,call.method.equals("seal"))); break;
                            case "frames": reply.success(frames); break;
                            case "done": result="complete"; reply.success(true); done.countDown(); break;
                            default: reply.notImplemented();
                        }
                    } catch (Exception e) {reply.error("private",e.getClass().getSimpleName(),null);}
                });
                surface=ImageReader.newInstance(720,1280,PixelFormat.RGBA_8888,4,
                    HardwareBuffer.USAGE_GPU_SAMPLED_IMAGE | HardwareBuffer.USAGE_GPU_COLOR_OUTPUT);
                surface.setOnImageAvailableListener(r->{
                    try (android.media.Image frame=r.acquireLatestImage()) {if(frame!=null)frames++;}
                },new Handler(Looper.getMainLooper()));
                FlutterRenderer renderer=engine.getRenderer();
                renderer.startRenderingToSurface(surface.getSurface(),false);
                renderer.surfaceChanged(720,1280);
                FlutterRenderer.ViewportMetrics m=new FlutterRenderer.ViewportMetrics();
                m.width=720; m.height=1280; m.devicePixelRatio=2;
                // A FlutterView normally supplies both constraints in onMeasure.
                m.minWidth=m.maxWidth=m.width;
                m.minHeight=m.maxHeight=m.height;
                renderer.setViewportMetrics(m);
                engine.getDartExecutor().executeDartEntrypoint(DartExecutor.DartEntrypoint.createDefault());
                engine.getLifecycleChannel().appIsResumed();
            });
            done.await(105,TimeUnit.SECONDS);
        } catch (Exception e) {result=e.getClass().getSimpleName();}
        finally {
            runOnMainSync(()->{
                if(engine!=null) {engine.getRenderer().stopRenderingToSurface(); engine.destroy();}
                if(surface!=null) surface.close();
            });
            Bundle data=new Bundle(); data.putString("net01",result);
            finish(result.equals("complete") ? -1 : 1,data);
        }
    }
}
