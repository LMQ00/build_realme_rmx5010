import android.os.IBinder;
import android.os.Parcel;
import android.os.Process;
import java.io.File;
import java.io.FileOutputStream;

/**
 * 17.0 libhmbirdm 的客户端场景心跳（type=9 HMBIRD_SCENE_HEARTBEAT）循环。
 *
 * processSceneEnter 会向 HmbirdMsgServer 排一个 5s 后的 id=10（TIMEOUT）消息；
 * notifyInfoSync(type=9) 经 processNotifyInfo 会重排这条 5s 消息。不续期时
 * manager 会走 processSceneExit 自动 detach（不是内核回滚）。
 *
 * 用法：HmHeartbeat <service> <duration_seconds> <interval_ms> <state_file>
 * 只发 binder 事务并写状态文件，不改 sysctl / governor / 分区。
 */
public final class HmHeartbeat {
    static final String DESC = "vendor.oplus.hardware.hummingbird.IOplusHmbirdService";
    static final int TRANSACT_NOTIFY_INFO_SYNC = 3;
    static final int TYPE_HMBIRD_SCENE_HEARTBEAT = 9;

    static String clean(String s) {
        if (s == null) return "";
        String out = s.replace('\n', ' ').replace('\r', ' ').replace('\t', ' ');
        if (out.length() > 160) out = out.substring(0, 160);
        return out;
    }

    static void writeState(String path, long pid, long start, long deadline,
                           int intervalMs, int ok, int fail, long lastOk,
                           String lastStatus, String lastError,
                           boolean running, String reason) {
        StringBuilder sb = new StringBuilder();
        sb.append("pid=").append(pid).append('\n');
        sb.append("running=").append(running ? 1 : 0).append('\n');
        sb.append("start_epoch=").append(start).append('\n');
        sb.append("deadline_epoch=").append(deadline).append('\n');
        sb.append("interval_ms=").append(intervalMs).append('\n');
        sb.append("count_ok=").append(ok).append('\n');
        sb.append("fail_count=").append(fail).append('\n');
        sb.append("last_ok_epoch=").append(lastOk).append('\n');
        sb.append("last_status=").append(clean(lastStatus)).append('\n');
        sb.append("last_error=").append(clean(lastError)).append('\n');
        sb.append("reason=").append(clean(reason)).append('\n');
        byte[] data = sb.toString().getBytes();
        try {
            File f = new File(path);
            File dir = f.getParentFile();
            if (dir != null) dir.mkdirs();
            File tmp = new File(path + ".tmp");
            FileOutputStream out = new FileOutputStream(tmp);
            try {
                out.write(data);
            } finally {
                out.close();
            }
            if (!tmp.renameTo(f)) {
                tmp.delete();
                FileOutputStream out2 = new FileOutputStream(f);
                try {
                    out2.write(data);
                } finally {
                    out2.close();
                }
            }
        } catch (Throwable t) {
            System.out.println("HmHeartbeat: writeState failed: " + clean(t.toString()));
        }
    }

    static IBinder getService(String name) throws Exception {
        Class<?> sm = Class.forName("android.os.ServiceManager");
        java.lang.reflect.Method m = sm.getDeclaredMethod("getService", String.class);
        m.setAccessible(true);
        return (IBinder) m.invoke(null, name);
    }

    public static void main(String[] a) throws Exception {
        if (a.length < 4) {
            System.err.println("usage: HmHeartbeat <service> <seconds> <interval_ms> <state_file>");
            System.exit(2);
        }
        String name = a[0];
        int duration = Integer.parseInt(a[1]);
        int interval = Integer.parseInt(a[2]);
        if (interval < 100) interval = 100;
        String state = a[3];
        long pid = Process.myPid();
        long start = System.currentTimeMillis() / 1000L;
        long deadline = start + duration;
        int ok = 0;
        int fail = 0;
        long lastOk = 0;
        String lastStatus = "none";
        String lastError = "";
        String reason = "running";

        IBinder b = null;
        try {
            b = getService(name);
        } catch (Throwable t) {
            lastError = t.toString();
        }
        if (b == null) {
            writeState(state, pid, start, deadline, interval, ok, fail, lastOk,
                       "no_service", lastError, false, "no_service");
            System.out.println("HmHeartbeat: service not found: " + name);
            System.exit(3);
        }

        writeState(state, pid, start, deadline, interval, ok, fail, lastOk,
                   lastStatus, lastError, true, reason);
        System.out.println("HmHeartbeat: start pid=" + pid + " duration=" + duration
                           + "s interval=" + interval + "ms type="
                           + TYPE_HMBIRD_SCENE_HEARTBEAT);

        boolean firstOk = false;
        while (System.currentTimeMillis() / 1000L < deadline) {
            long now = System.currentTimeMillis();
            Parcel data = Parcel.obtain();
            Parcel reply = Parcel.obtain();
            try {
                data.writeInterfaceToken(DESC);
                data.writeInt(TYPE_HMBIRD_SCENE_HEARTBEAT);
                data.writeString("");
                boolean transactOk = b.transact(TRANSACT_NOTIFY_INFO_SYNC, data, reply, 0);
                int st = -1;
                int svc = -1;
                if (reply.dataAvail() >= 4) {
                    st = reply.readInt();
                    if (st == -8 && reply.dataAvail() >= 4) {
                        svc = reply.readInt();
                    } else if (st == 0 && reply.dataAvail() >= 4) {
                        reply.readInt();
                    }
                }
                boolean success = transactOk && st == 0;
                if (transactOk) {
                    lastStatus = (st == -8) ? ("status=-8 svc=" + svc) : ("status=" + st);
                } else {
                    lastStatus = "transact=false";
                }
                if (success) {
                    ok++;
                    lastOk = System.currentTimeMillis() / 1000L;
                    lastError = "";
                    if (!firstOk) {
                        firstOk = true;
                        System.out.println("HmHeartbeat: first ok count=" + ok);
                    }
                } else {
                    fail++;
                    lastError = "transact=" + transactOk + " " + lastStatus;
                    if (fail <= 3 || (fail % 10) == 0) {
                        System.out.println("HmHeartbeat: fail #" + fail + " " + lastError);
                    }
                }
            } catch (Throwable t) {
                fail++;
                lastError = t.toString();
                lastStatus = "exception";
                if (fail <= 3 || (fail % 10) == 0) {
                    System.out.println("HmHeartbeat: fail #" + fail + " " + clean(lastError));
                }
            } finally {
                data.recycle();
                reply.recycle();
            }

            writeState(state, pid, start, deadline, interval, ok, fail, lastOk,
                       lastStatus, lastError, true, reason);

            long nextMs = now + interval;
            long left = Math.min(nextMs, deadline * 1000L) - System.currentTimeMillis();
            if (left > 0) {
                try {
                    Thread.sleep(left);
                } catch (InterruptedException ie) {
                    reason = "interrupted";
                    break;
                }
            }
        }
        if ("running".equals(reason)) reason = "lease_expired";
        writeState(state, pid, start, deadline, interval, ok, fail, lastOk,
                   lastStatus, lastError, false, reason);
        System.out.println("HmHeartbeat: stop pid=" + pid + " count_ok=" + ok
                           + " fail_count=" + fail + " reason=" + reason);
    }
}
