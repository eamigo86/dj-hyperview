# dj-hyperview

New to Hyperview? Start with the [Django-to-Hyperview request lifecycle](quickstart.md#request-lifecycle), including a screen-to-fragment example.

[Step-by-step SSE guide](realtime.md): setup, lists, forms and host responsibilities.

Serve consumer-owned Hyperview markup through Django without bundling
application screens into the package.

## Start here

1. [Install dj-hyperview](installation.md).
2. [Serve your first screen](quickstart.md).
3. [Configure template resolution](configuration.md) for your deployment.
4. [Resolve a canonical template name](api-reference.md#resolution-and-sources)
   through the public package API.
5. Explore [HyperTodo](https://github.com/eamigo86/HyperTodo), the maintained
   Django and Expo test application for dj-hyperview.

The package owns resolution, validation, raw-template caching, HTTP responses,
and optional database publication. Your Django project owns every screen,
schema, route, and application decision.

## Release maturity

**0.1.0b5** changes no runtime behavior or schema contract from 0.1.0b4: it adds a
verified mobile getting-started guide, documentation standards and compatibility
notes. 0.1.0b4 reduced repeated template compilation, rendered-document validation
and Admin draft-check work. The package retains the security and reliability
corrections of 0.1.0b3 and the corrected 0.111.0 contract introduced in 0.1.0b2,
using bundled schema revision `r4`; 0.1.0b1 began the beta line. Review the
[beta compatibility policy](api-reference.md#beta-compatibility-policy),
[verified scope](testing.md#verified-scope) and [roadmap](roadmap.md) before
adoption. Entries under *Unreleased* in the [changelog](changelog.md) are not part
of any release. Beta is not universal production proof.

## Supported baseline

- Python 3.12 through 3.14.
- Django 5.2 and 6.1.
- Hyperview markup contract 0.111.0 in 0.1.0b5, b4, b3 and b2; earlier b1 used 0.110.0. See
  [Hyperview compatibility](hyperview-compatibility.md).

dj-hyperview does not ship application screens, runtime application HXML,
Redis, or a required database app.

Choose the next guide for your source:

- [Use filesystem sources](filesystem.md) for the smallest deployment.
- [Publish through the database](database-admin.md) when editors need Django
  admin publication and optional HXML authoring. Schema validation is automatic
  and does not need this app.
- [Configure cache consistency](cache-consistency.md) only when caching is needed.
- [Harden names and XML](security.md) before accepting authored templates.
- [Add custom HXML elements](custom-schemas.md) when a mobile client extends
  the Hyperview vocabulary.
- [Return documents and fragments](http-responses.md) with the right client contract.
- [Create a mobile client](mobile-getting-started.md), or compare the result with
  the HyperTodo test application.
- [Test a consumer integration](testing.md) across supported Django versions.
- [Release and roll back](release-rollback.md) with reproducible gates.
- [Review release changes](changelog.md) before upgrading.

Use the [public Python API reference](api-reference.md) when integrating package
objects directly. Contributors should begin with the
[contributing guide](contributing.md).
