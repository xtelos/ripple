package com.acme;

import spock.lang.*

class SetupSpec extends Specification {
  def setup() { throw new RuntimeException('setup broke') }
  def 'a'() { expect: true }
  def 'b'() { expect: true }
}
