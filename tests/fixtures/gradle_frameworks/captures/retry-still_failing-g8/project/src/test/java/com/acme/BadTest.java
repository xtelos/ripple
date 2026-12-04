package com.acme;

import org.junit.jupiter.api.*;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.*;
import static org.junit.jupiter.api.Assertions.*;
import java.nio.file.*;

public class BadTest {
  @Test void bad() { fail("always"); }
  @Test void good() { }
}
