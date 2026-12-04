package com.acme;

import spock.lang.*

class SkipSpec extends Specification {
  @Ignore def 'off'() { expect: false }
  @IgnoreIf({ true }) def 'off by condition'() { expect: false }
  @Requires({ false }) def 'needs'() { expect: false }
  def 'on'() { expect: true }
}
