# JVM (Java and Kotlin)

`Spotless`, `ktlint`, `google-java-format`, `Error Prone`, `SpotBugs`, `detekt`, and `NullAway` own what this file leaves out. Honor the JDK and Kotlin language versions declared in `pom.xml` or `build.gradle*`.

## Language & Types (Java)

- `JVM-JAVA-1` Honor the declared JDK floor; use `record` for immutable data carriers, `sealed` hierarchies with exhaustive `switch` expressions, `List.of`, `Map.of`, and `Set.of`, and `var` only when the type is clear at the declaration site
- `JVM-JAVA-2` Never return `null` for an empty collection or `Optional`; return an empty collection or `Optional.empty()`. Never use `Optional` as a field or method parameter
- `JVM-JAVA-3` Use `BigDecimal` constructed from `String` (never `double`) for money and exact decimals, and `java.time` (`Instant`, `LocalDate`, `Duration`, `Clock`) instead of `Date` or `Calendar`
- `JVM-JAVA-4` Override `hashCode` whenever a class overrides `equals`, based on immutable identity and never on mutable fields used as map or set keys
- `JVM-JAVA-5` Never mutate shared static state or expose internal mutable collections without defensive copies or unmodifiable views

## Language & Types (Kotlin)

- `JVM-KT-1` Honor the declared Kotlin version floor; use `val`, immutable collection interfaces (`List`, `Set`, `Map`), `data class` for value objects, and `sealed interface` or `sealed class` with exhaustive `when`
- `JVM-KT-2` Never use the non-null assertion operator `!!` in production code, and specify explicit nullability (`T` or `T?`) at public Java interop boundaries instead of platform types
- `JVM-KT-3` Never put mutable properties (`var`) or mutable collections inside a `data class` value object or key, and do not expose `MutableList` or `MutableMap` on public interfaces
- `JVM-KT-4` Use `lateinit var` only for framework-injected fields whose lifecycle the framework manages; pass other collaborators through constructor parameters or `lazy`
- `JVM-KT-5` Keep scope functions (`let`, `apply`, `run`, `also`, `with`) shallow and unnested; use named local variables when nesting obscures `this` and `it`

## Resources & Errors

- `JVM-ERRORS-1` Manage `AutoCloseable` and `Closeable` resources (streams, JDBC connections, statements, result sets, HTTP bodies) with `try`-with-resources in Java or `.use { ... }` in Kotlin
- `JVM-ERRORS-2` Never swallow exceptions in an empty `catch` block or catch `Throwable` or `Error` outside a top-level boundary; call `Thread.currentThread().interrupt()` when catching `InterruptedException`, and never swallow `CancellationException` in Kotlin coroutines
- `JVM-ERRORS-3` Preserve the original cause when translating exceptions at a boundary (`new DomainException("...", cause)`)
- `JVM-ERRORS-4` Validate external input and domain invariants at the boundary with explicit checks; do not rely on Java `assert` because production JVMs disable assertions by default

## Concurrency & Coroutines

- `JVM-CONCURRENCY-1` Never launch unbounded threads or use `GlobalScope` in Kotlin; run concurrent work inside a structured `CoroutineScope`, `StructuredTaskScope`, or a bounded `ExecutorService` that shuts down cleanly on termination
- `JVM-CONCURRENCY-2` Never run blocking input and output or CPU-heavy loops on `Dispatchers.Main`, `Dispatchers.Default`, or reactive event loops (Reactor, Netty); offload blocking calls to `Dispatchers.IO` or a dedicated bounded scheduler
- `JVM-CONCURRENCY-3` Guard mutable state shared across threads or coroutines with `Atomic*`, `ConcurrentHashMap`, `ReentrantLock`, or a coroutine `Mutex`; never hold a `synchronized` monitor across blocking input and output on virtual threads (Java 21+) or across suspension points
- `JVM-CONCURRENCY-4` Propagate timeouts and cancellation across outbound calls and coroutine boundaries; never synchronize production workflows or tests with `Thread.sleep` or `delay` polling
- `JVM-CONCURRENCY-5` Do not share non-thread-safe stateful objects (`SimpleDateFormat`, `Matcher`, mutable builders) across threads

## Security

- `JVM-SECURITY-1` Never deserialize untrusted data with Java native serialization (`ObjectInputStream`), `XMLDecoder`, or permissive default-typing Jackson (`enableDefaultTyping` or `activateDefaultTyping` with an unrestricted validator)
- `JVM-SECURITY-2` Use parameterized queries (`PreparedStatement`, JPA named parameters, jOOQ, Exposed) for all SQL and JPQL; never concatenate untrusted input into query strings
- `JVM-SECURITY-3` Disable external entities (XXE) on XML parsers (`DocumentBuilderFactory`, `SAXParserFactory`, `XMLInputFactory`), and invoke `ProcessBuilder` with an argument list (never `sh -c` with interpolated input) and explicit timeouts
- `JVM-SECURITY-4` Use `SecureRandom` (never `java.util.Random` or `kotlin.random.Random`) for tokens, keys, and nonces, and `MessageDigest.isEqual` for constant-time secret comparison

## Spring Boot & JPA

- `JVM-SPRING-1` Use constructor injection for Spring beans; never use field injection (`@Autowired` on fields) or static service locators in production code
- `JVM-SPRING-2` Put `@Transactional` on the public application service boundary (never on private or self-invoked methods where proxies do not intercept), mark read-only queries `@Transactional(readOnly = true)`, and never hold a database transaction open across remote HTTP or queue calls
- `JVM-SPRING-3` Never expose JPA `@Entity` classes directly in controller request or response bodies; map to dedicated DTOs and validate external inputs with Bean Validation (`@Valid`)
- `JVM-SPRING-4` Prevent N+1 queries on lazy JPA associations (`FetchType.LAZY` on `@ManyToOne` and `@OneToOne`) with `JOIN FETCH`, `@EntityGraph`, or projection queries; do not rely on Open Session in View (`spring.jpa.open-in-view=true`) to trigger lazy loading in controllers
- `JVM-SPRING-5` Never base JPA entity `equals` and `hashCode` on a database-generated `@Id` alone or on lazy associations; in Kotlin, do not use `data class` for JPA `@Entity` classes

## Testing

- `JVM-TESTS-1` Isolate filesystem state with JUnit `@TempDir` and inject `java.time.Clock` (or Kotlin `TestDispatcher` and `runTest`) instead of wall-clock sleeps; never write to shared repository paths in tests
- `JVM-TESTS-2` Use `@ParameterizedTest` (JUnit 5) for table-driven cases, and test Spring slices (`@WebMvcTest`, `@DataJpaTest`) or Testcontainers for HTTP and persistence contracts instead of booting `@SpringBootTest` for pure unit logic
- `JVM-TESTS-3` Assert observable behavior and state transitions; do not mock value objects, entities, or the unit under test
