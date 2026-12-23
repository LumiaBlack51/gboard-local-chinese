package local.gboard.voice;

import ai.onnxruntime.*;
import android.content.Context;
import java.io.File;
import java.util.HashMap;
import java.util.Map;

/** Static acoustic graphs. A partially delegated graph is a failed load. */
final class Hexagon {
    final OrtEnvironment env;
    private final String backend;
    private final File directory;

    Hexagon(Context app, File directory) throws OrtException {
        env = OrtEnvironment.getEnvironment();
        env.setTelemetry(false);
        backend = app.getApplicationInfo().nativeLibraryDir + "/libQnnHtp.so";
        this.directory = directory;
    }

    OrtSession load(String name) throws OrtException {
        File graph = new File(directory, name + ".onnx");
        File cache = new File(directory, name + "-htp.onnx");
        if (cache.isFile()) {
            try {
                return open(cache, null);
            } catch (OrtException stale) {
                if (!graph.isFile()) throw stale;
                cache.delete();
            }
        }
        return open(graph, cache);
    }

    private OrtSession open(File model, File cache) throws OrtException {
        try (OrtSession.SessionOptions options = new OrtSession.SessionOptions()) {
            Map<String, String> qnn = new HashMap<>();
            qnn.put("backend_path", backend);
            qnn.put("htp_performance_mode", "burst");
            qnn.put("enable_htp_fp16_precision", "1");
            qnn.put("htp_graph_finalization_optimization_mode", "1");
            options.addQnn(qnn);
            options.addConfigEntry("session.disable_cpu_ep_fallback", "1");
            options.setIntraOpNumThreads(1);
            if (cache != null) {
                options.addConfigEntry("ep.context_enable", "1");
                options.addConfigEntry("ep.context_embed_mode", "0");
                options.addConfigEntry("ep.context_file_path", cache.getPath());
            }
            return env.createSession(model.getPath(), options);
        }
    }
}
