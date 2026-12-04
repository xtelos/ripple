package com.acme;

import spock.lang.*

class SetupSpec extends Specification {
  def setupSpec() { throw new RuntimeException('setupSpec broke') }
  def 'a'() { expect: true }
  def 'b'() { expect: true }
}
