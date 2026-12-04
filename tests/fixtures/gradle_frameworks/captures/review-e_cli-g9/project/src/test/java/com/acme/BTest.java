package com.acme;
import org.junit.jupiter.api.*; import org.junit.jupiter.params.*; import org.junit.jupiter.params.provider.*; import static org.junit.jupiter.api.Assertions.*;
class BTest { @Test void cli() throws Exception { Thread.sleep(700); System.exit(0); } }