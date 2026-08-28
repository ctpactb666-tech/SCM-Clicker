package com.scm.gameassistant;

import android.app.*;import android.content.*;import android.content.pm.PackageManager;import android.media.projection.MediaProjectionManager;import android.net.Uri;import android.os.*;import android.provider.Settings;import android.view.*;import android.widget.*;import java.security.SecureRandom;

public class MainActivity extends Activity {
 static final int OVERLAY=10, MIC=11, NOTIFY=12, CAPTURE=13;
 MediaProjectionManager mpm;
 @Override public void onCreate(Bundle b){super.onCreate(b); mpm=(MediaProjectionManager)getSystemService(MEDIA_PROJECTION_SERVICE); build();}
 void build(){LinearLayout l=new LinearLayout(this);l.setOrientation(LinearLayout.VERTICAL);l.setPadding(36,40,36,40); TextView t=new TextView(this);t.setText("SCM GAME ASSISTANT\n\nПервый запуск: выдайте разрешения, затем откройте игру.");t.setTextSize(20);l.addView(t); Button start=new Button(this);start.setText("Включить SCM поверх игры");start.setOnClickListener(v->enable());l.addView(start); Button rec=new Button(this);rec.setText("Запросить разрешение записи экрана");rec.setOnClickListener(v->requestCapture());l.addView(rec);setContentView(l);}
 void enable(){if(!Settings.canDrawOverlays(this)){startActivityForResult(new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:"+getPackageName())),OVERLAY);return;}if(Build.VERSION.SDK_INT>=23&&checkSelfPermission("android.permission.RECORD_AUDIO")!=PackageManager.PERMISSION_GRANTED){requestPermissions(new String[]{"android.permission.RECORD_AUDIO"},MIC);return;}if(Build.VERSION.SDK_INT>=33&&checkSelfPermission("android.permission.POST_NOTIFICATIONS")!=PackageManager.PERMISSION_GRANTED){requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"},NOTIFY);return;}startService(new Intent(this,OverlayService.class));Toast.makeText(this,"SCM Assistant включён",Toast.LENGTH_SHORT).show();}
 void requestCapture(){if(!Settings.canDrawOverlays(this)){enable();return;}startActivityForResult(mpm.createScreenCaptureIntent(),CAPTURE);}
 @Override protected void onActivityResult(int r,int c,Intent d){super.onActivityResult(r,c,d);if(r==OVERLAY||r==MIC||r==NOTIFY)enable();if(r==CAPTURE&&c==RESULT_OK&&d!=null){Intent i=new Intent(this,OverlayService.class);i.setAction(OverlayService.ACTION_START_RECORDING);i.putExtra(OverlayService.EXTRA_RESULT_CODE,c);i.putExtra(OverlayService.EXTRA_RESULT_DATA,d);startService(i);}}
}
