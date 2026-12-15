import android.os.IBinder;
import android.os.Parcel;
import java.io.FileInputStream;
import java.io.ByteArrayOutputStream;

public final class HmClient {
    static final String DESC = "vendor.oplus.hardware.hummingbird.IOplusHmbirdService";

    static String read(String p) throws Exception {
        FileInputStream in = new FileInputStream(p);
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        byte[] buf = new byte[65536];
        int n;
        while ((n = in.read(buf)) > 0) bos.write(buf, 0, n);
        in.close();
        return new String(bos.toByteArray(), "UTF-8");
    }

    public static void main(String[] a) throws Exception {
        String name = a[0];
        int code = Integer.parseInt(a[1]);
        int type = a.length > 2 ? Integer.parseInt(a[2]) : -1;
        String xml = "";
        if (a.length > 3 && !a[3].equals("-")) xml = read(a[3]);
        Class<?> sm = Class.forName("android.os.ServiceManager");
        java.lang.reflect.Method m = sm.getDeclaredMethod("getService", String.class);
        m.setAccessible(true);
        IBinder b = (IBinder) m.invoke(null, name);
        System.out.println("SERVICE=" + name + " found=" + (b != null) + " binder=" + b);
        if (b == null) return;
        Parcel data = Parcel.obtain();
        Parcel reply = Parcel.obtain();
        data.writeInterfaceToken(DESC);
        if (type >= 0) data.writeInt(type);
        if (a.length > 3) data.writeString(xml);
        try {
            System.out.println("TRANSACT_OK=" + b.transact(code, data, reply, 0));
        } catch (Throwable t) {
            System.out.println("TRANSACT_EX=" + t);
        }
        System.out.println("REPLY_SIZE=" + reply.dataSize());
        try {
            int st = reply.readInt();
            System.out.println("STATUS=" + st);
            if (st == 0) {
                if (reply.dataAvail() >= 4) System.out.println("RET=" + reply.readInt());
                else System.out.println("RET=<none>");
            } else if (st == -8) {
                System.out.println("SVC_CODE=" + (reply.dataAvail() >= 4 ? reply.readInt() : "<none>"));
            } else {
                System.out.println("MSG=" + reply.readString());
            }
        } catch (Throwable t) {
            System.out.println("READ_EX=" + t);
        }
        data.recycle();
        reply.recycle();
    }
}
