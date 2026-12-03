package com.acme;

import spock.lang.*

class BrokenSpec extends Specification {
  def 'a'() { expect: undefinedThing.foo() == 1
  }
  int x = 
}
