package com.acme;

import org.junit.jupiter.api.*;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.*;
import static org.junit.jupiter.api.Assertions.*;
import java.nio.file.*;

public class FlakyTest {
  @BeforeEach void setUp() throws Exception { if (Flaky.firstAttempt("setup")) { throw new RuntimeException("setup broke once"); } }
  @Test void a() { }
}
