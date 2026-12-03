package com.acme;

import java.nio.file.*

object Flaky {
  @JvmStatic fun firstAttempt(name: String): Boolean {
    val dir = Paths.get("build/flaky"); Files.createDirectories(dir)
    val f = dir.resolve(name)
    if (Files.exists(f)) return false
    Files.createFile(f); return true
  }
}
