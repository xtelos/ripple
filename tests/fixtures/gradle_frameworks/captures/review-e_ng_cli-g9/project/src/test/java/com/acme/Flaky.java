package com.acme;
import java.nio.file.*;
public class Flaky {
  public static int n(String name) throws Exception { // 1 on the first call
    Path d = Paths.get("build/flaky"); Files.createDirectories(d); Path f = d.resolve(name);
    int k = Files.exists(f) ? Integer.parseInt(Files.readString(f)) + 1 : 1; Files.writeString(f, "" + k); return k; }
}
