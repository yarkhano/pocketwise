import 'dart:async';
import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;

import 'models.dart';

class ApiException implements Exception {
  const ApiException(this.message, {this.statusCode});

  final String message;
  final int? statusCode;

  @override
  String toString() => message;
}

class Api {
  /// Phone with `adb reverse tcp:8000 tcp:8000` and Chrome both reach the PC
  /// at 127.0.0.1. Android emulator: pass http://10.0.2.2:8000/api/v1.
  /// Override with --dart-define=API_BASE_URL=... and fully restart the app.
  static const baseUrl = String.fromEnvironment(
    'API_BASE_URL',
    defaultValue: 'http://127.0.0.1:8000/api/v1',
  );

  static const _accessKey = 'pocketwise_access_token';
  static const _refreshKey = 'pocketwise_refresh_token';
  static const _storage = FlutterSecureStorage();
  static const _timeout = Duration(seconds: 20);
  static const _pageSize = 200;

  final http.Client _client;
  final Future<String?> Function(String key) _readToken;
  final Future<void> Function(String key, String value) _writeToken;
  final Future<void> Function(String key) _deleteToken;

  String? _accessToken;
  String? _refreshToken;
  Future<void>? _loading;
  Future<bool>? _refreshing;

  Api({
    http.Client? client,
    Future<String?> Function(String key)? readToken,
    Future<void> Function(String key, String value)? writeToken,
    Future<void> Function(String key)? deleteToken,
  }) : _client = client ?? http.Client(),
       _readToken = readToken ?? ((key) => _storage.read(key: key)),
       _writeToken =
           writeToken ?? ((key, value) => _storage.write(key: key, value: value)),
       _deleteToken = deleteToken ?? ((key) => _storage.delete(key: key));

  void dispose() {
    _client.close();
  }

  // ---------------------------------------------------------------------------
  // Session storage
  // ---------------------------------------------------------------------------

  Future<void> _ensureLoaded() => _loading ??= _readSession();

  Future<void> _readSession() async {
    try {
      _accessToken = await _readToken(_accessKey);
      _refreshToken = await _readToken(_refreshKey);
    } catch (_) {
      _accessToken = null;
      _refreshToken = null;
    }

    if ((_accessToken ?? '').isEmpty || (_refreshToken ?? '').isEmpty) {
      _accessToken = null;
      _refreshToken = null;
    }
  }

  Future<void> _saveSession(dynamic response) async {
    if (response is! Map) {
      throw const ApiException('The server returned an unexpected sign-in response.');
    }

    final access = response['access_token'];
    final refresh = response['refresh_token'];

    if (access is! String ||
        access.isEmpty ||
        refresh is! String ||
        refresh.isEmpty) {
      throw const ApiException('The server returned an unexpected sign-in response.');
    }

    _accessToken = access;
    _refreshToken = refresh;

    try {
      await _writeToken(_accessKey, access);
      await _writeToken(_refreshKey, refresh);
    } catch (_) {
      // Storage failed: the session still works in memory until the app closes.
    }
  }

  Future<void> _clearSession() async {
    _accessToken = null;
    _refreshToken = null;

    try {
      await _deleteToken(_accessKey);
      await _deleteToken(_refreshKey);
    } catch (_) {
      // Nothing more can be done; in-memory credentials are already cleared.
    }
  }

  // ---------------------------------------------------------------------------
  // Authentication
  // ---------------------------------------------------------------------------

  /// True when saved credentials exist and the server did not reject them.
  /// A network failure keeps the session so the home screen can offer Retry.
  Future<bool> restoreSession() async {
    await _ensureLoaded();

    if (_accessToken == null || _refreshToken == null) return false;

    try {
      await _request('GET', '/users/me');
      return true;
    } on ApiException catch (error) {
      if (error.statusCode == 401) {
        await _clearSession();
        return false;
      }

      return true;
    }
  }

  Future<void> register(String fullName, String email, String password) async {
    await _request(
      'POST',
      '/auth/register',
      body: {
        'full_name': fullName.trim(),
        'email': email.trim(),
        'password': password,
      },
      authenticated: false,
      retry: false,
    );
  }

  Future<void> login(String email, String password) async {
    final response = await _request(
      'POST',
      '/auth/login',
      body: {'email': email.trim(), 'password': password},
      authenticated: false,
      retry: false,
    );

    await _saveSession(response);
  }

  /// Always clears the local session. Returns a warning when the server could
  /// not confirm that the session was closed.
  Future<String?> logout() async {
    await _ensureLoaded();

    final token = _refreshToken;
    String? warning;

    try {
      if (token != null) {
        await _request(
          'POST',
          '/auth/logout',
          body: {'refresh_token': token},
          authenticated: false,
          retry: false,
        );
      }
    } on ApiException {
      warning =
          'You were signed out on this device, but the server could not '
          'confirm that the session was closed.';
    } finally {
      await _clearSession();
    }

    return warning;
  }

  /// All callers share one in-flight renewal.
  Future<bool> _refreshSession() {
    final running = _refreshing;
    if (running != null) return running;

    final future = _performRefresh().whenComplete(() => _refreshing = null);
    _refreshing = future;
    return future;
  }

  Future<bool> _performRefresh() async {
    final token = _refreshToken;
    if (token == null) return false;

    try {
      final response = await _request(
        'POST',
        '/auth/refresh',
        body: {'refresh_token': token},
        authenticated: false,
        retry: false,
      );

      await _saveSession(response);
      return true;
    } on ApiException catch (error) {
      if (error.statusCode == 401) {
        await _clearSession();
        return false;
      }

      rethrow;
    }
  }

  // ---------------------------------------------------------------------------
  // HTTP
  // ---------------------------------------------------------------------------

  Future<http.Response> _send(
    String method,
    Uri uri,
    Map<String, String> headers,
    String? body,
  ) async {
    final request = http.Request(method, uri)..headers.addAll(headers);

    if (body != null) request.body = body;

    final streamed = await _client.send(request);
    return http.Response.fromStream(streamed);
  }

  Future<dynamic> _request(
    String method,
    String path, {
    Json? body,
    Map<String, String>? query,
    bool authenticated = true,
    bool retry = true,
  }) async {
    await _ensureLoaded();

    final headers = <String, String>{'Accept': 'application/json'};

    if (body != null) headers['Content-Type'] = 'application/json';

    if (authenticated) {
      final token = _accessToken;

      if (token == null) {
        throw const ApiException('Please log in to continue.', statusCode: 401);
      }

      headers['Authorization'] = 'Bearer $token';
    }

    final uri = Uri.parse('$baseUrl$path').replace(
      queryParameters: (query == null || query.isEmpty) ? null : query,
    );

    final http.Response response;

    try {
      response = await _send(
        method,
        uri,
        headers,
        body == null ? null : jsonEncode(body),
      ).timeout(_timeout);
    } on TimeoutException {
      throw const ApiException(
        'The server took too long to respond. If you were saving, check your '
        'records before trying again.',
      );
    } catch (_) {
      throw const ApiException(
        'Could not reach the server. Check the connection and try again.',
      );
    }

    if (response.statusCode == 401 && authenticated && retry) {
      final renewed = await _refreshSession();

      if (renewed) {
        return _request(
          method,
          path,
          body: body,
          query: query,
          authenticated: authenticated,
          retry: false,
        );
      }

      throw const ApiException(
        'Your session has expired. Please log in again.',
        statusCode: 401,
      );
    }

    if (response.statusCode >= 200 && response.statusCode < 300) {
      final text = utf8.decode(response.bodyBytes, allowMalformed: true);

      if (text.trim().isEmpty) return null;

      try {
        return jsonDecode(text);
      } on FormatException {
        throw const ApiException('The server returned an unreadable response.');
      }
    }

    throw ApiException(_errorMessage(response), statusCode: response.statusCode);
  }

  static String _errorMessage(http.Response response) {
    final status = response.statusCode;

    if (status == 429) {
      return 'Too many attempts. Please wait a moment and try again.';
    }

    if (status >= 500) {
      return 'The server had a problem. Please try again in a moment.';
    }

    try {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes));

      if (decoded is Map) {
        final detail = decoded['detail'];

        if (detail is String && detail.trim().isNotEmpty) return detail;

        if (detail is List) {
          final messages = <String>[];

          for (final entry in detail) {
            if (entry is! Map) continue;

            final message = entry['msg'];
            if (message is! String || message.isEmpty) continue;

            String? field;
            final location = entry['loc'];

            if (location is List) {
              for (final part in location.reversed) {
                if (part is String && part != 'body') {
                  field = part.replaceAll('_', ' ');
                  break;
                }
              }
            }

            messages.add(
              field == null || field.isEmpty
                  ? message
                  : '${field[0].toUpperCase()}${field.substring(1)}: $message',
            );
          }

          if (messages.isNotEmpty) return messages.join('\n');
        }
      }
    } catch (_) {
      // Fall through to the generic messages below.
    }

    if (status == 404) return 'The requested record was not found.';
    if (status == 409) return 'This change conflicts with existing data.';
    if (status == 422) return 'Some of the information entered is not valid.';
    if (status == 401) return 'Your credentials were not accepted.';

    return 'The request failed (status $status).';
  }

  /// Reads every page. Never returns a partial list as if it were complete.
  Future<List<Json>> _all(
    String path, {
    Map<String, String> query = const {},
  }) async {
    final rows = <Json>[];
    var offset = 0;
    var total = 0;

    while (true) {
      final response = await _request(
        'GET',
        path,
        query: {...query, 'limit': '$_pageSize', 'offset': '$offset'},
      );

      if (response is! Map) {
        throw const ApiException('The server returned an invalid list.');
      }

      final items = response['items'];
      final count = response['total'];

      if (items is! List || count is! int) {
        throw const ApiException('The server returned an invalid list.');
      }

      for (final item in items) {
        if (item is! Map) {
          throw const ApiException('The server returned an invalid list.');
        }

        rows.add(Map<String, dynamic>.from(item));
      }

      total = count;
      offset += items.length;

      if (items.isEmpty || rows.length >= total) break;
    }

    if (rows.length < total) {
      throw const ApiException('The server returned an incomplete list.');
    }

    return rows;
  }

  // ---------------------------------------------------------------------------
  // Snapshot
  // ---------------------------------------------------------------------------

  Future<AppData> loadData() async {
    final profile = await _request('GET', '/users/me');

    if (profile is! Map) {
      throw const ApiException('The server returned an invalid profile.');
    }

    final categories = await _all(
      '/categories',
      query: const {'include_archived': 'true'},
    );
    final transactions = await _all('/transactions');
    final budgets = await _all('/budgets');
    final reminders = await _all('/reminders');
    final templates = await _all('/templates');

    try {
      return AppData(
        user: UserProfile.fromJson(Map<String, dynamic>.from(profile)),
        categories: categories.map(ExpenseCategory.fromJson).toList(),
        transactions: transactions.map(MoneyTransaction.fromJson).toList(),
        budgets: budgets.map(MonthlyBudget.fromJson).toList(),
        reminders: reminders.map(BillReminder.fromJson).toList(),
        templates: templates.map(QuickTemplate.fromJson).toList(),
      );
    } on ApiException {
      rethrow;
    } catch (_) {
      throw const ApiException(
        'The server returned data the app could not read.',
      );
    }
  }

  // ---------------------------------------------------------------------------
  // Writes: id 0 creates (POST); a persisted id edits (PATCH).
  // ---------------------------------------------------------------------------

  Future<void> _save(String path, int id, Json body) async {
    await _request(
      id == 0 ? 'POST' : 'PATCH',
      id == 0 ? path : '$path/$id',
      body: body,
    );
  }

  Future<void> _remove(String path, int id) async {
    await _request('DELETE', '$path/$id');
  }

  Future<void> saveCategory(ExpenseCategory value) {
    return _save('/categories', value.id, value.toInput());
  }

  Future<void> saveTransaction(MoneyTransaction value) {
    return _save('/transactions', value.id, value.toInput());
  }

  Future<void> deleteTransaction(int id) => _remove('/transactions', id);

  Future<void> saveBudget(MonthlyBudget value) {
    return _save('/budgets', value.id, value.toInput());
  }

  Future<void> deleteBudget(int id) => _remove('/budgets', id);

  Future<void> saveReminder(BillReminder value) {
    return _save('/reminders', value.id, value.toInput());
  }

  Future<void> deleteReminder(int id) => _remove('/reminders', id);

  Future<void> saveTemplate(QuickTemplate value) {
    return _save('/templates', value.id, value.toInput());
  }

  Future<void> deleteTemplate(int id) => _remove('/templates', id);

  Future<void> updateProfile({
    required String fullName,
    required bool remindersEnabled,
  }) async {
    await _request(
      'PATCH',
      '/users/me',
      body: {
        'full_name': fullName.trim(),
        'reminders_enabled': remindersEnabled,
      },
    );
  }

  Future<void> changePassword(String currentPassword, String newPassword) async {
    // The server answers a wrong current password with 401, which must not be
    // mistaken for an expired access token. Validate/renew the token first,
    // then send the change without the automatic refresh-and-retry.
    await _request('GET', '/users/me');

    await _request(
      'POST',
      '/users/me/password',
      body: {
        'current_password': currentPassword,
        'new_password': newPassword,
      },
      retry: false,
    );

    // The server revoked every session of this account.
    await _clearSession();
  }
}