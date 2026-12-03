package com.acme;

import spock.lang.*

class GreenSpec extends Specification {
  def 'adds items'() { expect: 1 + 1 == 2 }
  def 'second feature'() { expect: true }
  def third() { expect: 'a'.size() == 1 }
}
