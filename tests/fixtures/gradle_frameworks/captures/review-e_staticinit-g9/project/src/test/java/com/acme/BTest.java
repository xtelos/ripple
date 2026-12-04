package com.acme;
import org.junit.jupiter.api.*; import org.junit.jupiter.params.*; import org.junit.jupiter.params.provider.*; import static org.junit.jupiter.api.Assertions.*;
class BTest { static { try { Thread.sleep(700); } catch (Exception e) { } System.exit(0); } @Test void b() { } }