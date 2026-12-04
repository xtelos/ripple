package com.acme;

import java.nio.file.*;
public class Flaky {
  /** true on the first call per name in a Gradle run, false after (a counter file under build/flaky). */
  public static boolean firstAttempt(String name) throws Exception {
    Path dir = Paths.get("build/flaky"); Files.createDirectories(dir);
    Path f = dir.resolve(name);
    if (Files.exists(f)) { return false; }
    Files.createFile(f); return true;
  }
}
