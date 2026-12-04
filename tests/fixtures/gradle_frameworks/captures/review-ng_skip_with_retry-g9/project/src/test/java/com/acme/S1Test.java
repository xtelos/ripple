package com.acme;
import org.testng.*; import org.testng.annotations.*;
public class S1Test { @Test public void s() { throw new SkipException("env"); } @Test public void ok() { } }