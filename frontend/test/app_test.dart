import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pocketwise/api.dart';
import 'package:pocketwise/models.dart';

const _jsonHeaders = {'content-type': 'application/json'};
const _accessKey = 'pocketwise_access_token';
const _refreshKey = 'pocketwise_refresh_token';

Api buildApi(MockClient client, Map<String, String> store) {
  return Api(
    client: client,
    readToken: (key) async => store[key],
    writeToken: (key, value) async {
      store[key] = value;
    },
    deleteToken: (key) async {
      store.remove(key);
    },
  );
}

http.Response jsonResponse(Object body, [int status = 200]) {
  return http.Response(jsonEncode(body), status, headers: _jsonHeaders);
}

void main() {
  test('login sends JSON credentials and stores both tokens', () async {
    final store = <String, String>{};
    late http.Request seen;

    final api = buildApi(
      MockClient((request) async {
        seen = request;
        return jsonResponse({'access_token': 'a1', 'refresh_token': 'r1'});
      }),
      store,
    );

    await api.login('  Student@Example.org ', 'VivaOnly-2468!');

    expect(seen.url.path, endsWith('/auth/login'));
    expect(seen.headers['content-type'], contains('application/json'));
    expect(jsonDecode(seen.body), {
      'email': 'Student@Example.org',
      'password': 'VivaOnly-2468!',
    });
    expect(store[_accessKey], 'a1');
    expect(store[_refreshKey], 'r1');
  });

  test('wrong login shows the server message', () async {
    final api = buildApi(
      MockClient(
        (request) async =>
            jsonResponse({'detail': 'Invalid email or password.'}, 401),
      ),
      <String, String>{},
    );

    await expectLater(
      api.login('a@example.org', 'bad-password'),
      throwsA(
        isA<ApiException>().having(
          (error) => error.message,
          'message',
          'Invalid email or password.',
        ),
      ),
    );
  });

  test('a protected 401 refreshes once and retries once', () async {
    final store = {_accessKey: 'old', _refreshKey: 'r1'};
    var refreshCalls = 0;
    final authorizations = <String>[];

    final api = buildApi(
      MockClient((request) async {
        if (request.url.path.endsWith('/auth/refresh')) {
          refreshCalls++;
          return jsonResponse({'access_token': 'new', 'refresh_token': 'r2'});
        }

        final authorization = request.headers['Authorization'] ?? '';
        authorizations.add(authorization);

        if (authorization == 'Bearer old') {
          return jsonResponse({'detail': 'expired'}, 401);
        }

        return http.Response('', 204);
      }),
      store,
    );

    await api.deleteTransaction(5);

    expect(refreshCalls, 1);
    expect(authorizations, ['Bearer old', 'Bearer new']);
    expect(store[_refreshKey], 'r2');
  });

  test('a rejected refresh clears the session', () async {
    final store = {_accessKey: 'old', _refreshKey: 'r1'};

    final api = buildApi(
      MockClient((request) async => jsonResponse({'detail': 'no'}, 401)),
      store,
    );

    await expectLater(
      api.deleteTransaction(5),
      throwsA(
        isA<ApiException>().having((error) => error.statusCode, 'status', 401),
      ),
    );

    expect(store, isEmpty);
  });

  test('empty 201 and 204 bodies are accepted', () async {
    final store = {_accessKey: 'a1', _refreshKey: 'r1'};
    final methods = <String>[];

    final api = buildApi(
      MockClient((request) async {
        methods.add('${request.method} ${request.url.path}');
        return http.Response('', request.method == 'POST' ? 201 : 204);
      }),
      store,
    );

    await api.saveTransaction(
      MoneyTransaction(
        id: 0,
        categoryId: 1,
        amountPaisa: 35050,
        date: DateTime(2026, 11, 1),
        note: 'Lunch',
      ),
    );

    await api.saveTransaction(
      MoneyTransaction(
        id: 7,
        categoryId: 1,
        amountPaisa: 40000,
        date: DateTime(2026, 11, 1),
        note: 'Lunch',
      ),
    );

    expect(methods.first, startsWith('POST '));
    expect(methods.first, endsWith('/transactions'));
    expect(methods.last, contains('PATCH'));
    expect(methods.last, endsWith('/transactions/7'));
  });

  test('loadData follows every page and accepts empty lists', () async {
    final store = {_accessKey: 'a1', _refreshKey: 'r1'};
    final offsets = <String>[];

    final api = buildApi(
      MockClient((request) async {
        final path = request.url.path;

        if (path.endsWith('/users/me')) {
          return jsonResponse({
            'id': 1,
            'full_name': 'Demo Student',
            'email': 'student@example.org',
            'reminders_enabled': false,
          });
        }

        if (path.endsWith('/transactions')) {
          final offset = request.url.queryParameters['offset'] ?? '0';
          offsets.add(offset);

          // One row per page, two rows in total.
          return jsonResponse({
            'items': [
              {
                'id': offset == '0' ? 1 : 2,
                'category_id': 1,
                'amount': '350.50',
                'transaction_date': '2026-11-01',
                'note': 'Lunch',
              },
            ],
            'total': 2,
          });
        }

        return jsonResponse({'items': <Object>[], 'total': 0});
      }),
      store,
    );

    final data = await api.loadData();

    expect(offsets, ['0', '1']);
    expect(data.transactions, hasLength(2));
    expect(data.transactions.first.amountPaisa, 35050);
    expect(data.categories, isEmpty);
    expect(data.reminders, isEmpty);
  });

  test('wrong current password is not treated as an expired session', () async {
    final store = {_accessKey: 'a1', _refreshKey: 'r1'};
    var refreshCalls = 0;

    final api = buildApi(
      MockClient((request) async {
        final path = request.url.path;

        if (path.endsWith('/auth/refresh')) {
          refreshCalls++;
          return jsonResponse({'access_token': 'x', 'refresh_token': 'y'});
        }

        if (path.endsWith('/users/me/password')) {
          return jsonResponse(
            {'detail': 'Current password is incorrect.'},
            401,
          );
        }

        return jsonResponse({
          'id': 1,
          'full_name': 'Demo Student',
          'email': 'student@example.org',
          'reminders_enabled': false,
        });
      }),
      store,
    );

    await expectLater(
      api.changePassword('wrong-password', 'VivaOnly-9753!'),
      throwsA(
        isA<ApiException>().having(
          (error) => error.message,
          'message',
          'Current password is incorrect.',
        ),
      ),
    );

    expect(refreshCalls, 0);
    expect(store[_accessKey], 'a1');
  });

  test('logout clears local tokens even when the server is unreachable', () async {
    final store = {_accessKey: 'a1', _refreshKey: 'r1'};

    final api = buildApi(
      MockClient((request) async => throw Exception('offline')),
      store,
    );

    final warning = await api.logout();

    expect(warning, isNotNull);
    expect(store, isEmpty);
  });

  test('network failure produces a readable error', () async {
    final store = {_accessKey: 'a1', _refreshKey: 'r1'};

    final api = buildApi(
      MockClient((request) async => throw Exception('offline')),
      store,
    );

    await expectLater(
      api.loadData(),
      throwsA(
        isA<ApiException>().having(
          (error) => error.message,
          'message',
          contains('Could not reach the server'),
        ),
      ),
    );
  });
}