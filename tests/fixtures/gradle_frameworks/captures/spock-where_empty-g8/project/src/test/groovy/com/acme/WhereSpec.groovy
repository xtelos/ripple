package com.acme;

import spock.lang.*

class WhereSpec extends Specification {
  def 'sum'() {
    expect: a + b == c
    where:
    [a, b, c] << []
  }
}
