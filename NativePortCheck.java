import java.util.Arrays;
import net.fabricmc.api.*;
import net.fabricmc.loader.api.FabricLoader;
import net.fabricmc.loader.impl.launch.knot.Knot;

public final class NativePortCheck {
    public static void main(String[] args) throws Exception {
        String id = args[0], target = args[1];
        ClassLoader cl = new Knot(EnvType.CLIENT).init(new String[]{"--gameDir", System.getProperty("user.dir")});
        FabricLoader loader = FabricLoader.getInstance();
        if (!loader.isModLoaded(id) || loader.getEnvironmentType() != EnvType.CLIENT ||
            !loader.getModContainer("minecraft").orElseThrow().getMetadata().getVersion().getFriendlyString().equals(target))
            throw new AssertionError("Fabric did not resolve the target client");
        Class.forName("net.minecraft.SharedConstants", true, cl).getMethod("tryDetectVersion").invoke(null);
        Class.forName("net.minecraft.server.Bootstrap", true, cl).getMethod("bootStrap").invoke(null);
        Class<?> mc = Class.forName("net.minecraft.client.Minecraft", false, cl);
        int count = 0;
        for (var entry : loader.getEntrypointContainers("main", ModInitializer.class)) {
            if (entry.getProvider().getMetadata().getId().equals(id)) {
                entry.getEntrypoint().onInitialize();
                count++;
            }
        }
        for (var entry : loader.getEntrypointContainers("client", ClientModInitializer.class)) {
            if (entry.getProvider().getMetadata().getId().equals(id)) {
                entry.getEntrypoint().onInitializeClient();
                count++;
            }
        }
        if (count == 0) throw new AssertionError("No entrypoint ran");
        if ("fast-xp".equals(id)) {
            if (count != 2 || Arrays.stream(mc.getDeclaredMethods()).noneMatch(m ->
                m.getName().contains("fast") && m.getName().endsWith("init"))) {
                throw new AssertionError("Missing client injection");
            }
            var c = cl.loadClass("name.modid.client.FastXpClient");
            Object config = c.getMethod("getConfig").invoke(null);
            if (config == null) throw new AssertionError("Config did not initialize");
            var cfg = config.getClass();
            cfg.getMethod("setEnabled",boolean.class).invoke(config,false);
            Object reloaded = cfg.getConstructor().newInstance();
            cfg.getMethod("load").invoke(reloaded);
            if (!Boolean.FALSE.equals(cfg.getMethod("isEnabled").invoke(reloaded))) throw new AssertionError("Config roundtrip");
            System.out.println("PASS client injection and config roundtrip");
        }
        System.out.println("PASS native-port " + id + " " + target + " entrypoints=" + count);
        System.exit(0);
    }
}
