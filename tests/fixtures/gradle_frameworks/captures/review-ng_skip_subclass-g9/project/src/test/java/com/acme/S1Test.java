package com.acme;
import org.testng.*; import org.testng.annotations.*;
public class S1Test { public static class NotHere extends SkipException { public NotHere() { super("no docker"); } } @Test public void s() { throw new NotHere(); } @Test public void ok() { } }