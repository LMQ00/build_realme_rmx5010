import android.os.IBinder;
import android.os.Parcel;

public final class HmOsense {
    static final String DESC = "com.oplus.osense.IOsenseResManager";
    public static void main(String[] a) throws Exception {
        // args: <eventId> <type> <begin 0/1> <pid> <pkg> <reason>
        int eventId = Integer.parseInt(a[0]);
        int type = Integer.parseInt(a[1]);
        int begin = Integer.parseInt(a[2]);
        int pid = Integer.parseInt(a[3]);
        String pkg = a[4];
        String reason = a[5];
        Class<?> sm = Class.forName("android.os.ServiceManager");
        java.lang.reflect.Method m = sm.getDeclaredMethod("getService", String.class);
        m.setAccessible(true);
        IBinder b = (IBinder) m.invoke(null, "osensemanager");
        System.out.println("SERVICE=" + (b != null) + " binder=" + b);
        if (b == null) return;
        Parcel data = Parcel.obtain();
        Parcel reply = Parcel.obtain();
        data.writeInterfaceToken(DESC);
        data.writeInt(eventId);
        data.writeInt(type);
        data.writeInt(begin);
        data.writeInt(pid);
        data.writeString(pkg);
        data.writeString(reason);
        try {
            System.out.println("TRANSACT_OK=" + b.transact(10017, data, reply, 0));
        } catch (Throwable t) {
            System.out.println("TRANSACT_EX=" + t);
        }
        try { System.out.println("REPLY=" + reply.readInt()); } catch (Throwable t) { System.out.println("READ_EX=" + t); }
        data.recycle(); reply.recycle();
    }
}
