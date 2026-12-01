from thought.formlib import (FlaskForm, StringField, TextAreaField, PasswordField, BooleanField, SubmitField,
                             MultipleFileField, SelectField, IntegerField, DataRequired, Email, EqualTo)


class LoginForm(FlaskForm):
    username = StringField('Username', validators=[DataRequired()])
    password = PasswordField('Password', validators=[DataRequired()])
    remember_me = BooleanField('Remember Me')
    submit = SubmitField('Sign In')


class CreateUserForm(FlaskForm):
    username = StringField('Username', validators=[DataRequired()])
    password = PasswordField('Password', validators=[DataRequired()])
    email = StringField('Email', validators=[DataRequired(), Email()])
    invite = StringField('Invite code')
    note = TextAreaField('Tell us a little about yourself (optional)')
    submit = SubmitField('Join Thought')


class PostForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired()])
    content = TextAreaField('Content', validators=[DataRequired()])
    images = MultipleFileField('Images')
    visibility = SelectField('Visibility', choices=[('public', 'Public'), ('followers', 'Followers Only'), ('private', 'Private')])
    post_to = SelectField('Post To', choices=[('account', 'My Account')])
    is_poll = BooleanField('Create Poll')
    poll_options = StringField('Poll Options (comma separated)')
    poll_multiple = BooleanField('Allow multiple choices')
    is_draft = BooleanField('Save as Draft')
    confidence = IntegerField('How sure are you? (%)', render_kw={"min": 0, "max": 100, "placeholder": "Optional"})
    cw = StringField('Content warning', render_kw={"maxlength": 80, "placeholder": "Optional, e.g. spoilers for the finale"})
    publish_at = StringField('Publish later', render_kw={"type": "datetime-local"})
    submit = SubmitField('Post')


class SettingsForm(FlaskForm):
    username = StringField('Username', validators=[DataRequired()])
    email = StringField('Email', validators=[DataRequired(), Email()])
    content = TextAreaField('About Me', validators=[DataRequired()])
    is_private = BooleanField('Private Account')
    submit = SubmitField('Update')


class RequestResetForm(FlaskForm):
    email = StringField('Email', validators=[DataRequired(), Email()])
    submit = SubmitField('Request Password Reset')

class ResetPasswordForm(FlaskForm):
    password = PasswordField('Password', validators=[DataRequired()])
    confirm_password = PasswordField('Confirm Password',
                                     validators=[DataRequired(), EqualTo('password')])
    submit = SubmitField('Reset Password')


class CommentForm(FlaskForm):
    content = TextAreaField('Your Comment', validators=[DataRequired()], render_kw={"class": "form-control", "rows": 3})
    kind = SelectField('Kind', choices=[('comment', 'Comment'), ('support', 'Supports'), ('challenge', 'Challenges'),
                                        ('question', 'Question'), ('evidence', 'Evidence')], default='comment')
    submit = SubmitField('Post Comment', render_kw={"class": "btn btn-primary mt-2"})


class RepositoryForm(FlaskForm):
    name = StringField('Repository Name', validators=[DataRequired()])
    description = TextAreaField('Description')
    submit = SubmitField('Create Repository')
