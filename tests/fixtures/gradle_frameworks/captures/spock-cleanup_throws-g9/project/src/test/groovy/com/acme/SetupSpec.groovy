package com.acme;

import spock.lang.*

class SetupSpec extends Specification {
  def cleanup() { throw new RuntimeException('cleanup broke') }
  def 'a'() { expect: true }
}
