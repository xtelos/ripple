package com.acme
import spock.lang.*
class ASpec extends Specification { def "linter reports"() { expect: println("/tmp/x/Broken.groovy: 9: Unexpected input"); true } }